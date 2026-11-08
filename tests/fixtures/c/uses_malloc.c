/* Deliberately uses dynamic memory for tests (rules.forbid_dynamic_alloc): lines 8 and 13. */
#include <stdint.h>
#include <stdlib.h>

uint32_t *fake_buffer(uint32_t count);
uint32_t *fake_buffer(uint32_t count)
{
    return (uint32_t *)malloc(count * sizeof(uint32_t));
}
void fake_release(uint32_t *buf);
void fake_release(uint32_t *buf)
{
    free(buf); /* a comment naming malloc() is not a call */
}
