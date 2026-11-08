/* Deliberately broken for tests: a missing semicolon after the declaration on line 5. */
#include <stdint.h>

int32_t fake_sum(int32_t a, int32_t b);
int32_t fake_value = 3
int32_t fake_sum(int32_t a, int32_t b)
{
    return a + b + fake_value;
}
