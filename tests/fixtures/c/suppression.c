/* Deliberately hides diagnostics for tests: every kind of suppression Tamga reports. */
#include <stdint.h>

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wconversion"
uint8_t fake_narrow(uint32_t word);
uint8_t fake_narrow(uint32_t word)
{
    uint8_t low = word;
    return low;
}
#pragma GCC diagnostic pop

int32_t fake_unused(int32_t x);
int32_t fake_unused(int32_t x)
{
    int32_t y; // cppcheck-suppress unassignedVariable
    return x; // NOLINT
}
#pragma diag_suppress 552
