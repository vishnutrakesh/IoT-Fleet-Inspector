#pragma once
#include <sys/time.h>
#include <ctime>
#include <cstdio>
#include <cstring>
#include <cctype>
#include <cstdint>

// The backend emits canonical UTC timestamps. All command comparisons use milliseconds.
inline int64_t wallMs() {
    timeval tv{};
    gettimeofday(&tv,nullptr);
    return tv.tv_sec<1704067200 ? 0 : (int64_t)tv.tv_sec*1000+tv.tv_usec/1000;
}
inline void toIso(int64_t ms,char out[30]) {
    time_t sec=ms/1000;
    tm t{};
    gmtime_r(&sec,&t);
    char date[21]{};
    strftime(date,sizeof(date),"%Y-%m-%dT%H:%M:%S",&t);
    snprintf(out,30,"%s.%03dZ",date,int(ms%1000));
}
inline int64_t fromIso(const char* s) {
    if (!s) return 0;
    size_t len=strlen(s);
    if (len<20 || len>27 || s[len-1]!='Z') return 0;
    int yr,mo,day,hr,mi,sec,used=0;
    if (sscanf(s,"%4d-%2d-%2dT%2d:%2d:%2d%n",&yr,&mo,&day,&hr,&mi,&sec,&used)!=6 || used!=19) return 0;
    int fraction=0;
    if (s[19]=='.') {
        if (len<22) return 0;
        int factor=100;
        for (size_t i=20;i<len-1;++i) {
            if (!isdigit(static_cast<unsigned char>(s[i]))) return 0;
            fraction+=(s[i]-'0')*factor;
            factor/=10;
        }
    } else if (len!=20) return 0;
    if (yr<2024 || yr>2037 || mo<1 || mo>12 || day<1 || day>31 || hr>23 || mi>59 || sec>59) return 0;
    tm t{};
    t.tm_year=yr-1900; t.tm_mon=mo-1; t.tm_mday=day; t.tm_hour=hr; t.tm_min=mi; t.tm_sec=sec;
    time_t epoch=mktime(&t);  // setup() sets TZ=UTC0.
    if (epoch<0) return 0;
    char canonical[30]{};
    toIso((int64_t)epoch*1000,canonical);
    return strncmp(canonical,s,19)==0 ? (int64_t)epoch*1000+fraction : 0;
}
