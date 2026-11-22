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
}
