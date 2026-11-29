#include "../include/policy.h"
#include <cassert>
#include <limits>

int main() {
    using namespace fleet;
    Limits p{32,75,100,32.0f,27.2f}; // Test fixture only.
    bool latched=false;
    assert(valid(p));
    assert(!valid(Limits{80,75,100,32.0f,27.2f}));
    assert(guard(26,true,latched,p)==Guard::normal);
    assert(appliedDuty(Guard::normal,55,p)==55);
    assert(guard(33,false,latched,p)==Guard::overheat);
    assert(appliedDuty(Guard::overheat,32,p)==100);
    assert(guard(30,true,latched,p)==Guard::overheat);
    assert(guard(std::numeric_limits<float>::quiet_NaN(),false,latched,p)==Guard::overheat);
    assert(guard(27,true,latched,p)==Guard::normal);
    assert(guard(26,false,latched,p)==Guard::noBackend);
    assert(appliedDuty(Guard::noBackend,35,p)==75);
    assert(appliedDuty(Guard::noTemperature,90,p)==90);
    assert(lifetime(20000,24000,23000,19000));
    assert(!lifetime(20000,24000,24000,19000));
    assert(!lifetime(20000,24000,23000,21000));
    assert(!lifetime(20000,85000,23000,19000));

    // ---- load limit ----
    LoadLimits l{20,60,45.0f,28.0f,10.0f};     // Test fixture only.
    assert(validLoad(l,p));
    assert(!validLoad(LoadLimits{20,60,31.0f,28.0f,10.0f},p));      // shutdown must be above critical
    assert(!validLoad(LoadLimits{70,60,45.0f,28.0f,10.0f},p));      // minimum above fallback
    const float nan=std::numeric_limits<float>::quiet_NaN();
    LoadTrip t=LoadTrip::none;
    t=loadTrip(30,5,t,l);  assert(t==LoadTrip::none);
    t=loadTrip(46,5,t,l);  assert(t==LoadTrip::overTemperature);
    assert(appliedLoad(t,100,true,l)==0);
    assert(!loadAllowed(t,50,0));                                  // cannot be raised while tripped
    assert(loadAllowed(t,0,0));
    t=loadTrip(30,5,t,l);  assert(t==LoadTrip::overTemperature);   // still above the release temperature
    t=loadTrip(nan,5,t,l); assert(t==LoadTrip::overTemperature);   // unreadable sensor keeps the trip
    t=loadTrip(27,5,t,l);  assert(t==LoadTrip::none);
    t=loadTrip(25,14,t,l); assert(t==LoadTrip::overCurrent);       // 1.3 x critical current
    assert(appliedLoad(t,100,true,l)==20);
    assert(appliedLoad(t,10,true,l)==10);
    t=loadTrip(25,11,t,l); assert(t==LoadTrip::overCurrent);       // current still above critical
    t=loadTrip(25,9,t,l);  assert(t==LoadTrip::none);
    assert(appliedLoad(LoadTrip::none,100,true,l)==100);
    assert(appliedLoad(LoadTrip::none,100,false,l)==60);           // no temperature: fall back to the safe limit
    assert(appliedLoad(LoadTrip::none,40,false,l)==40);
    assert(appliedLoad(LoadTrip::none,150,true,l)==100);
    assert(loadLabel(LoadTrip::none)==nullptr);
}
