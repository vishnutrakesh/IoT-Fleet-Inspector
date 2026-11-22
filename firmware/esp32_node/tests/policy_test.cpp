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
}
