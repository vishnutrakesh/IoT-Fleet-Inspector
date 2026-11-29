#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>

namespace fleet {
struct Limits { int minimum, fallback, maximum; float critical, clear; };
enum class Guard { normal, overheat, noTemperature, noBackend };

inline bool valid(const Limits& p) {
    return p.minimum>0 && p.minimum<=p.fallback && p.fallback<=p.maximum &&
           p.maximum<=100 && std::isfinite(p.critical) && std::isfinite(p.clear) &&
           p.clear<p.critical;
}
inline Guard guard(float temperature, bool backendFresh, bool& hotLatched, const Limits& p) {
    if (std::isfinite(temperature)) {
        if (temperature>=p.critical) hotLatched=true;
        if (temperature<=p.clear) hotLatched=false;
    }
    if (hotLatched) return Guard::overheat;
    if (!std::isfinite(temperature)) return Guard::noTemperature;
    return backendFresh?Guard::normal:Guard::noBackend;
}
inline int appliedDuty(Guard g, int requested, const Limits& p) {
    const int bounded=std::max(p.minimum,std::min(requested,p.maximum));
    if (g==Guard::overheat) return p.maximum;
    return g==Guard::normal?bounded:std::max(bounded,p.fallback);
}
inline const char* label(Guard g) {
    switch(g) {
        case Guard::overheat: return "Emergency thermal protection";
        case Guard::noTemperature: return "Temperature sensor fallback";
        case Guard::noBackend: return "Local connectivity fallback";
        default: return nullptr;
    }
}
inline bool lifetime(int64_t issue, int64_t expires, int64_t now, int64_t boot) {
    return now>0 && issue>0 && issue>=boot && expires>issue &&
           expires-issue<=60000 && now<expires && issue<=now+2000;
}

// ---- Load-limit actuator (optional second output: a dimmer / MOSFET / enable line that caps the controlled load). ----
// Same rules as the backend and hal/device.py: the device sheds load on its own, never trusts a command to raise it
// while its own protection is tripped, and holds a trip whenever the quantity that cleared it cannot be measured.
struct LoadLimits { int minimum, fallback; float shutdownC, releaseC, currentCritA; };
enum class LoadTrip { none, overTemperature, overCurrent };

inline bool validLoad(const LoadLimits& l, const Limits& p) {
    return l.minimum>=0 && l.minimum<=l.fallback && l.fallback<=100 &&
           std::isfinite(l.shutdownC) && l.shutdownC>p.critical &&
           std::isfinite(l.releaseC) && l.releaseC<p.critical && l.releaseC>0 &&
           std::isfinite(l.currentCritA) && l.currentCritA>0;
}
inline LoadTrip loadTrip(float temperature, float current, LoadTrip previous, const LoadLimits& l) {
    if (std::isfinite(temperature) && temperature>=l.shutdownC) return LoadTrip::overTemperature;
    if (std::isfinite(current) && current>=l.currentCritA*1.3f) return LoadTrip::overCurrent;
    if (previous==LoadTrip::none) return LoadTrip::none;
    // Release only on a valid measurement that is back inside limits; an unreadable sensor keeps the trip.
    const bool tempOk=std::isfinite(temperature) && temperature<=l.releaseC;
    const bool currentOk=!std::isfinite(current) || current<l.currentCritA;
    return tempOk && currentOk ? LoadTrip::none : previous;
}
inline int appliedLoad(LoadTrip trip, int requested, bool temperatureValid, const LoadLimits& l) {
    const int bounded=std::max(0,std::min(requested,100));
    if (trip==LoadTrip::overTemperature) return 0;
    if (trip==LoadTrip::overCurrent) return std::min(bounded,l.minimum);
    return temperatureValid?bounded:std::min(bounded,l.fallback);
}
inline const char* loadLabel(LoadTrip t) {
    switch(t) {
        case LoadTrip::overTemperature: return "Over-temperature load trip";
        case LoadTrip::overCurrent: return "Over-current load trip";
        default: return nullptr;
    }
}
// A command may not raise the limit above what local protection currently allows.
inline bool loadAllowed(LoadTrip trip, int target, int applied) {
    return target>=0 && target<=100 && (trip==LoadTrip::none || target<=applied);
}
}
