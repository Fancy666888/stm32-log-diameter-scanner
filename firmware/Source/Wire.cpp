#include "Wire.h"
#include "bsp.h"
TwoWire Wire;
void TwoWire::beginTransmission(uint8_t a)
{ address = a; txCount = 0; overflow = false; }
void TwoWire::write(uint8_t b)
{ if (txCount < sizeof(tx)) tx[txCount++] = b; else overflow = true; }
uint8_t TwoWire::endTransmission(void)
{
    if (overflow || !i2c_write(address, tx, txCount)) { ++errors; return 4; }
    return 0;
}
uint8_t TwoWire::requestFrom(uint8_t a, uint8_t count)
{
    rxCount = rxIndex = 0;
    if (count > sizeof(rx) || !i2c_read(a, rx, count)) { ++errors; return 0; }
    rxCount = count; return count;
}
int TwoWire::read(void)
{
    if (rxIndex >= rxCount) { ++errors; return -1; }
    return rx[rxIndex++];
}
