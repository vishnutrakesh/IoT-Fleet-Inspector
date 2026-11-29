#include "policy.h"
#include "wire_time.h"
#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <Wire.h>
#include <ArduinoJson.h>
#include <PubSubClient.h>
#include <Adafruit_SHT31.h>
#include <Adafruit_INA219.h>
#include <driver/gpio.h>
#include <esp_task_wdt.h>
#include <esp_timer.h>
#include <atomic>

#if __has_include("bench.h")
#include "bench.h"
#else
#include "bench.example.h"
#endif

using fleet::Guard;
const fleet::Limits limits{bench::minDuty,bench::fallbackDuty,bench::maxDuty,bench::criticalC,bench::clearC};
const fleet::LoadLimits loadLimits{bench::minLoad,bench::fallbackLoad,bench::shutdownC,bench::releaseC,bench::currentCritA};
constexpr bool hasLoad=bench::loadPin>=0;
constexpr uint8_t channel=0, loadChannel=1;
constexpr uint8_t resolution=8;
constexpr size_t fields=7;
const char* const names[fields]={"temperature_c","humidity_rh_pct","airflow_m_s","voltage_v","current_a","power_w","fan_rpm"};
Adafruit_SHT31 sht;
Adafruit_INA219 ina(bench::inaAddress);
WiFiClient plain;
WiFiClientSecure secureClient;
PubSubClient mqtt;
String base;
char bootId[26]{};
bool hardwareReady=false, shtReady=false, inaReady=false, hot=false, watchdogReady=false;
uint32_t sampleSeq=0, lastSample=0;
int duty=-1, requested=bench::fallbackDuty;
int loadApplied=100, loadRequested=100;
fleet::LoadTrip loadTripState=fleet::LoadTrip::none;
uint32_t fanBadSince=0;
bool fanFaultReported=false, eventPending=false;
char eventText[96]{};
bool manual=false;
Guard activeGuard=Guard::noTemperature;
portMUX_TYPE pulseMux=portMUX_INITIALIZER_UNLOCKED;
volatile uint32_t pulses=0;
std::atomic<uint32_t> backendAt{0};
std::atomic<bool> backendSeen{false};

struct Sample {
    int64_t timestamp=0;
    uint32_t seq=0;
    float v[fields]={NAN,NAN,NAN,NAN,NAN,NAN,NAN};
    int pwm=0, load=100;
    bool manual=false;
    Guard guard=Guard::noTemperature;
    fleet::LoadTrip trip=fleet::LoadTrip::none;
};
struct Command {
    char id[37]{};
    int target=0;
    bool manual=false, load=false;
    int64_t issue=0, expires=0;
};
struct Reply {
    char id[37]{}, reason[80]{};
    int applied=0, appliedLoad=-1;
    float rpm=NAN;
    int64_t at=0;
    bool accepted=false;
};
Sample latest;
QueueHandle_t readings,commandQueue,replyQueue;
Reply recent[16]{};
size_t recentIndex=0;
int64_t lastIssued=0, lastLoadIssued=0;

bool validOutput(int pin) {
    return pin>=0 && GPIO_IS_VALID_OUTPUT_GPIO(pin) && !(pin>=6 && pin<=11);
}
bool validBench() {
    if (!bench::commissioned || !fleet::valid(limits) || !validOutput(bench::sda) ||
        !validOutput(bench::scl) || !validOutput(bench::pwm) || bench::pwmHz<=0 ||
        bench::sampleMs<1000 || bench::sampleMs>5000 || bench::backendTimeoutMs<4000) return false;
    if (hasLoad && (!validOutput(bench::loadPin) || bench::loadHz<=0 || !fleet::validLoad(loadLimits,limits) ||
        (bench::currentCritA>0 && !bench::hasIna))) return false;
    int pins[]={bench::sda,bench::scl,bench::pwm,bench::tach,bench::airAdc,bench::loadPin};
    for (size_t i=0;i<6;i++) for(size_t j=i+1;j<6;j++)
        if (pins[i]>=0 && pins[i]==pins[j]) return false;
    if (bench::tach>=0 && (!GPIO_IS_VALID_GPIO(bench::tach) || (bench::tach>=6 && bench::tach<=11) || bench::pulsesPerRev<=0 || bench::ratedRpm<=0)) return false;
    if (bench::airAdc>=0 && (bench::airAdc<32 || bench::airAdc>39 || bench::airMinMv>=bench::airMaxMv ||
        bench::airMetresPerSecondPerMv<=0)) return false;
    return true;
}
void IRAM_ATTR tachPulse() {
    portENTER_CRITICAL_ISR(&pulseMux);
    ++pulses;
    portEXIT_CRITICAL_ISR(&pulseMux);
}
bool present(int address) {
    Wire.beginTransmission(address);
    return Wire.endTransmission()==0;
}
void setDuty(int percent) {
    if (duty==percent) return;
    int applied=constrain(percent,limits.minimum,limits.maximum);
    int raw=((bench::pwmInverted?100-applied:applied)*255+50)/100;
    ledcWrite(channel,raw);
    duty=applied;
}
void setLoad(int percent) {
    if (!hasLoad || loadApplied==percent) return;
    int applied=constrain(percent,0,100);
    ledcWrite(loadChannel,((bench::loadInverted?100-applied:applied)*255+50)/100);
    loadApplied=applied;
}
void refreshGuard() {
    bool fresh=backendSeen.load() && millis()-backendAt.load()<bench::backendTimeoutMs;
    activeGuard=fleet::guard(latest.v[0],fresh,hot,limits);
    setDuty(fleet::appliedDuty(activeGuard,requested,limits));
    if (hasLoad) {                       // independent of the backend: protection runs here whether or not the link is up
        loadTripState=fleet::loadTrip(latest.v[0],latest.v[4],loadTripState,loadLimits);
        setLoad(fleet::appliedLoad(loadTripState,loadRequested,std::isfinite(latest.v[0]),loadLimits));
    }
}
// The device verifies its own fan: a driven fan with no tach response is reported, not assumed healthy.
void verifyFan() {
    if (bench::tach<0 || duty<30 || !std::isfinite(latest.v[6])) { fanBadSince=0; return; }
    const bool bad=latest.v[6]<0.25f*bench::ratedRpm*duty/100.0f;
    if (!bad) { fanBadSince=0; fanFaultReported=false; return; }
    if (!fanBadSince) fanBadSince=millis();
    if (!fanFaultReported && millis()-fanBadSince>=6000) {
        fanFaultReported=true;
        snprintf(eventText,sizeof(eventText),"fan actuator fault: %d%% commanded, %.0f rpm measured",duty,latest.v[6]);
        eventPending=true;
    }
}
float plausible(float x,float low,float high) {
    return std::isfinite(x) && x>=low && x<=high ? x : NAN;
}
void sampleSensors(uint32_t elapsed) {
    latest=Sample{};
    latest.seq=++sampleSeq;
    latest.timestamp=wallMs();
    if (!present(bench::shtAddress)) shtReady=false;
    else if (!shtReady) shtReady=sht.begin(bench::shtAddress);
    if (shtReady) {
        latest.v[0]=plausible(sht.readTemperature(),-40,125);
        latest.v[1]=plausible(sht.readHumidity(),0,100);
    }
    if (bench::hasIna) {
        if (!present(bench::inaAddress)) inaReady=false;
        else if (!inaReady) inaReady=ina.begin(&Wire);
        if (inaReady) {
            latest.v[3]=plausible(ina.getBusVoltage_V(),0,80);
            latest.v[4]=plausible(ina.getCurrent_mA()/1000.0f,0,200);
            latest.v[5]=plausible(ina.getPower_mW()/1000.0f,0,16000);
        }
    }
    if (bench::airAdc>=0) {
        int mv=analogReadMilliVolts(bench::airAdc);
        if (mv>=bench::airMinMv && mv<=bench::airMaxMv)
            latest.v[2]=plausible((mv-bench::airZeroMv)*bench::airMetresPerSecondPerMv,0,120);
    }
    if (bench::tach>=0 && elapsed) {
        portENTER_CRITICAL(&pulseMux);
        uint32_t n=pulses; pulses=0;
        portEXIT_CRITICAL(&pulseMux);
        latest.v[6]=plausible(60000.0f*n/(float(elapsed)*bench::pulsesPerRev),0,40000);
    }
    refreshGuard();
    verifyFan();
    latest.pwm=duty; latest.manual=manual; latest.guard=activeGuard;
    latest.load=hasLoad?loadApplied:100; latest.trip=loadTripState;
    xQueueOverwrite(readings,&latest);
}
bool uuidShape(const char* s) {
    if (!s || strlen(s)!=36) return false;
    for (unsigned i=0;i<36;i++) {
        bool dash=i==8 || i==13 || i==18 || i==23;
        if (dash?s[i]!='-':!isxdigit(static_cast<unsigned char>(s[i]))) return false;
    }
    return true;
}
bool sendJson(const String& topic, JsonDocument& body, bool retain=false) {
    char payload[1536];
    if (measureJson(body)>=sizeof(payload)) return false;
    serializeJson(body,payload,sizeof(payload));
    return mqtt.publish(topic.c_str(),payload,retain);
}
void wireHeader(JsonDocument& doc) {
    doc["schema_version"]="1.0";
    doc["node_id"]=bench::node;
}
void publishAck(const Reply& r) {
    JsonDocument doc;
    wireHeader(doc);
    char ts[30]; toIso(r.at,ts);
    doc["timestamp"]=ts; doc["command_id"]=r.id; doc["accepted"]=r.accepted;
    doc["applied_pwm_pct"]=r.applied; doc["reason"]=r.reason;
    if (r.appliedLoad>=0) doc["applied_load_pct"]=r.appliedLoad;
    if (std::isfinite(r.rpm)) doc["fan_rpm"]=r.rpm; else doc["fan_rpm"]=nullptr;
    if (!sendJson(base+"command_ack",doc)) Serial.println("ACK publish failed; await bounded retry");
}
void rejectWire(const char* id,const char* why) {
    Sample s;
    if (!uuidShape(id) || !wallMs() || xQueuePeek(readings,&s,0)!=pdTRUE) {
        Serial.printf("Rejected MQTT command: %s\n",why);
        return;
    }
    Reply r{};
    strlcpy(r.id,id,sizeof(r.id)); strlcpy(r.reason,why,sizeof(r.reason));
    r.applied=s.pwm; r.rpm=s.v[6]; r.at=wallMs(); publishAck(r);
}
void receive(char* topic,byte* data,unsigned length) {
    if (length>1500) return;
    JsonDocument doc;
    if (deserializeJson(doc,data,length) || !doc.is<JsonObject>()) { Serial.println("Malformed MQTT JSON"); return; }
    if (!strcmp(topic,"fleet/backend/status")) {
        if (!doc["online"].is<bool>()) return;
        if (!doc["online"].as<bool>()) { backendSeen=false; return; }
        int64_t time=fromIso(doc["timestamp"] | "");
        int64_t now=wallMs();
        if (time && now && time<=now+2000 && now-time<(int64_t)bench::backendTimeoutMs) {
            backendAt=millis(); backendSeen=true;
        }
        return;
    }
    if (String(topic)!=base+"command") return;
    const char* id=doc["command_id"] | "";
    const char* mode=doc["mode"] | "";
    const char* reason=doc["reason"] | "";
    if (!uuidShape(id) || strcmp(doc["schema_version"] | "","1.0") || strcmp(doc["node_id"] | "",bench::node) ||
        (strcmp(doc["action"] | "","SET_FAN_PWM") && strcmp(doc["action"] | "","SET_LOAD_LIMIT")) ||
        (strcmp(mode,"MANUAL") && strcmp(mode,"AUTO")) || !*reason || strlen(reason)>120 || doc.size()!=9) {
        rejectWire(id,"Invalid contract or wrong node"); return;
    }
    const bool isLoad=!strcmp(doc["action"] | "","SET_LOAD_LIMIT");
    if (!doc[isLoad?"target_load_pct":"target_pwm_pct"].is<int>()) { rejectWire(id,"Invalid contract or wrong node"); return; }
    Command c{};
    strlcpy(c.id,id,sizeof(c.id));
    c.load=isLoad;
    c.manual=!strcmp(mode,"MANUAL"); c.target=doc[isLoad?"target_load_pct":"target_pwm_pct"].as<int>();
    c.issue=fromIso(doc["issued_at"] | ""); c.expires=fromIso(doc["expires_at"] | "");
    if (xQueueSend(commandQueue,&c,0)!=pdTRUE) rejectWire(id,"Local command queue full");
}
void handle(const Command& c) {
    Reply r{}; r.at=wallMs(); r.applied=duty; r.rpm=latest.v[6]; strlcpy(r.id,c.id,sizeof(r.id));
    const int64_t bootWall=r.at-esp_timer_get_time()/1000;
    const char* why=nullptr;
    refreshGuard();
    if (c.load) r.appliedLoad=loadApplied;
    if (!fleet::lifetime(c.issue,c.expires,r.at,bootWall)) why="Expired, pre-boot or invalid time";
    else if (c.load && !hasLoad) why="No load actuator";
    else if (c.load && (c.target<0 || c.target>100)) why="Outside local load bounds";
    else if (!c.load && (c.target<limits.minimum || c.target>limits.maximum)) why="Outside local duty bounds";
    else if (c.load) {
        for (const auto& previous:recent) if (previous.id[0] && !strcmp(c.id,previous.id)) {
            if (xQueueSend(replyQueue,&previous,0)!=pdTRUE) Serial.println("Duplicate ACK queue full");
            return;
        }
        refreshGuard();
        if (c.issue<lastLoadIssued) why="Superseded command";
        else if (!fleet::loadAllowed(loadTripState,c.target,loadApplied)) why="Local protection active";
        else {
            loadRequested=c.target; manual=c.manual; lastLoadIssued=c.issue;
            refreshGuard();
            r.accepted=loadApplied==fleet::appliedLoad(loadTripState,c.target,std::isfinite(latest.v[0]),loadLimits);
            why=r.accepted?"applied":"Local guard changed the applied value";
        }
    } else {
        for (const auto& previous:recent) if (previous.id[0] && !strcmp(c.id,previous.id)) {
            if (xQueueSend(replyQueue,&previous,0)!=pdTRUE) Serial.println("Duplicate ACK queue full");
            return;
        }
        if (c.issue<lastIssued) why="Superseded command";
        else if (fleet::appliedDuty(activeGuard,c.target,limits)!=c.target) why="Local protection active";
        else {
            requested=c.target; manual=c.manual; lastIssued=c.issue;
            refreshGuard();
            r.accepted=duty==c.target;
            why=r.accepted?"applied":"Local guard changed the applied value";
        }
    }
    r.applied=duty; if (c.load) r.appliedLoad=loadApplied;
    strlcpy(r.reason,why,sizeof(r.reason));
    if (r.accepted) { recent[recentIndex]=r; recentIndex=(recentIndex+1)%16; }
    if (xQueueSend(replyQueue,&r,0)!=pdTRUE) Serial.println("ACK queue full; await retry");
}
void publishSample(const Sample& s) {
    if (!s.timestamp || wallMs()-s.timestamp>2*(int64_t)bench::sampleMs) return;
    JsonDocument doc;
    wireHeader(doc);
    char ts[30]; toIso(s.timestamp,ts);
    doc["timestamp"]=ts; doc["boot_id"]=bootId; doc["source"]="physical"; doc["sequence"]=s.seq;
    auto sensors=doc["sensors"].to<JsonObject>();
    auto act=doc["actuator"].to<JsonObject>();
    act["fan_pwm_pct"]=s.pwm; act["mode"]=s.manual?"MANUAL":"AUTO";
    act["load_limit_pct"]=s.load; act["load_supported"]=hasLoad;
    auto why=fleet::label(s.guard);
    if (!why) why=fleet::loadLabel(s.trip);
    if (why) act["local_override"]=why; else act["local_override"]=nullptr;
    auto health=doc["health"].to<JsonObject>();
    health["heartbeat"]=true;
    auto faults=health["sensor_faults"].to<JsonArray>();
    auto optional=health["unsupported"].to<JsonArray>();
    for (size_t i=0;i<fields;i++) {
        bool fitted=i==2?bench::airAdc>=0:i>=3 && i<=5?bench::hasIna:i==6?bench::tach>=0:true;
        if (fitted && std::isfinite(s.v[i])) sensors[names[i]]=s.v[i];
        else {
            sensors[names[i]]=nullptr;
            if (fitted) faults.add(names[i]); else optional.add(names[i]);
        }
    }
    if (!sendJson(base+"telemetry",doc)) Serial.println("Telemetry publish failed");
}
void networkTask(void*) {
    WiFi.mode(WIFI_STA); WiFi.setAutoReconnect(true); WiFi.begin(bench::ssid,bench::wifiPassword);
    configTime(0,0,bench::ntp);
    if (bench::tls) { secureClient.setCACert(bench::ca); mqtt.setClient(secureClient); }
    else mqtt.setClient(plain);
    mqtt.setServer(bench::broker,bench::port); mqtt.setCallback(receive);
    mqtt.setBufferSize(1792); mqtt.setSocketTimeout(2); mqtt.setKeepAlive(8);
    uint32_t attempt=millis()-4000U, lastStatus=millis()-5000U, sentSeq=0;
    String statusTopic=base+"status";
    JsonDocument will; wireHeader(will); will["online"]=false;
    String offline; serializeJson(will,offline);
    for (;;) {
        if (WiFi.status()!=WL_CONNECTED || !wallMs()) { backendSeen=false; vTaskDelay(pdMS_TO_TICKS(100)); continue; }
        if (!mqtt.connected()) {
            backendSeen=false;
            if (millis()-attempt>=4000) {
                attempt=millis();
                if (mqtt.connect(bench::node,bench::node,bench::mqttPassword,statusTopic.c_str(),1,true,offline.c_str())) {
                    bool subscribed=mqtt.subscribe((base+"command").c_str(),1) && mqtt.subscribe("fleet/backend/status",1);
                    if (!subscribed) { Serial.println("MQTT subscription failed"); mqtt.disconnect(); }
                    lastStatus=millis()-5000U;
                }
            }
        } else {
            mqtt.loop();
            Reply r; while (xQueueReceive(replyQueue,&r,0)==pdTRUE) publishAck(r);
            Sample s;
            if (xQueuePeek(readings,&s,0)==pdTRUE && s.seq!=sentSeq) { sentSeq=s.seq; publishSample(s); }
            if (eventPending) {
                JsonDocument ev; wireHeader(ev); ev["message"]=eventText;
                if (sendJson(base+"event",ev)) eventPending=false;
            }
            if (millis()-lastStatus>=5000) {
                JsonDocument status; wireHeader(status); status["online"]=true;
                char ts[30]; toIso(wallMs(),ts); status["timestamp"]=ts;
                if (!sendJson(statusTopic,status,true)) Serial.println("Heartbeat publish failed");
                lastStatus=millis();
            }
        }
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}
void setup() {
    Serial.begin(115200); setenv("TZ","UTC0",1); tzset();
    if (!validBench()) { Serial.println("Bench profile uncommissioned or invalid; configure include/bench.h"); return; }
    if (!ledcSetup(channel,bench::pwmHz,resolution)) { Serial.println("PWM configuration failed"); return; }
    ledcAttachPin(bench::pwm,channel); setDuty(limits.fallback);
    if (hasLoad) {
        if (!ledcSetup(loadChannel,bench::loadHz,resolution)) { Serial.println("Load PWM configuration failed"); return; }
        ledcAttachPin(bench::loadPin,loadChannel); loadApplied=-1; setLoad(loadLimits.fallback);   // start at the safe limit until the first valid reading
    }
    readings=xQueueCreate(1,sizeof(Sample)); commandQueue=xQueueCreate(8,sizeof(Command)); replyQueue=xQueueCreate(8,sizeof(Reply));
    if (!readings || !commandQueue || !replyQueue) { Serial.println("Queue allocation failed; retaining boot duty"); return; }
    Wire.begin(bench::sda,bench::scl); Wire.setTimeOut(50);
    if (bench::tach>=0) { pinMode(bench::tach,INPUT); attachInterrupt(digitalPinToInterrupt(bench::tach),tachPulse,FALLING); }
    if (bench::airAdc>=0) pinMode(bench::airAdc,INPUT);
    snprintf(bootId,sizeof(bootId),"%08lx-%08lx",(unsigned long)esp_random(),(unsigned long)esp_random());
    base=String("fleet/")+bench::node+"/";
    hardwareReady=true; lastSample=millis();
    esp_task_wdt_init(8,true); watchdogReady=esp_task_wdt_add(nullptr)==ESP_OK;
    if (!watchdogReady) Serial.println("Task watchdog unavailable");
    if (!*bench::ssid || !*bench::broker || !*bench::mqttPassword || (bench::tls && !*bench::ca)) {
        Serial.println("MQTT settings incomplete; local cooling remains active"); return;
    }
    if (xTaskCreatePinnedToCore(networkTask,"fleet-network",10240,nullptr,1,nullptr,0)!=pdPASS)
        Serial.println("Network task failed; local cooling remains active");
}
void loop() {
    if (!hardwareReady) { delay(250); return; }
    if (watchdogReady) esp_task_wdt_reset();
    uint32_t t=millis(), elapsed=t-lastSample;
    if (elapsed>=bench::sampleMs) { lastSample=t; sampleSensors(elapsed); }
    refreshGuard();
    Command c;
    while (xQueueReceive(commandQueue,&c,0)==pdTRUE) handle(c);
    delay(10);
}
