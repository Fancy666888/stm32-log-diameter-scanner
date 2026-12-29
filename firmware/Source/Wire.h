#ifndef MINIMAL_WIRE_H
#define MINIMAL_WIRE_H
#include <stdint.h>
class TwoWire {
public:
    void beginTransmission(uint8_t address);
    void write(uint8_t b);
    uint8_t endTransmission(void);
    uint8_t requestFrom(uint8_t address, uint8_t count);
    int read(void);
    void clearErrors(void) { errors = 0; }
    bool failed(void) const { return errors != 0; }
private:
    uint8_t address, tx[32], rx[32], txCount, rxCount, rxIndex;
    bool overflow;
    uint32_t errors;
};
extern TwoWire Wire;
#endif
