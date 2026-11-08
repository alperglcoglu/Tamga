/* Deliberately lossy for tests: a 32-bit value narrowed to 8 bits without a cast (line 7). */
#include <stdint.h>

uint8_t fake_low_byte(uint32_t word);
uint8_t fake_low_byte(uint32_t word)
{
    uint8_t low = word;
    return low;
}
