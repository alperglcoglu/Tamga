/* test_main.c: host test of ad5941_init() and the register layer against sim_port.c. */
#include <stdio.h>

#include "ad5941.h"

extern struct ad5941_port sim_port;
struct ad5941_port {
    int locked;
    int accesses;
    int violations;
    int fail_after_setaddr;
    int reset_asserted;
    unsigned delay_us_total;
    uint16_t adiid;
    uint16_t chipid;
};

static int failures;
#define CHECK(c)                                                    \
    do {                                                            \
        if (!(c)) {                                                 \
            printf("FAIL line %d: %s\n", __LINE__, #c);             \
            failures++;                                             \
        }                                                           \
    } while (0)

int main(void)
{
    struct ad5941_init_options opt = {1U, 3U};
    struct ad5941_id id;
    uint32_t v = 0U;

    CHECK(ad5941_init(&sim_port, &opt, &id) == AD5941_OK);
    CHECK(id.adiid == 0x4144U && id.chipid == 0x5502U && id.part_id == 0x550U && id.revision == 2U);
    CHECK(sim_port.locked == 0 && sim_port.violations == 0 && sim_port.reset_asserted == 0);
    CHECK(sim_port.delay_us_total >= AD5941_RESET_PULSE_MIN_US + AD5941_T_WAKEUP_TYP_US);

    CHECK(ad5941_reg_read(&sim_port, 0x10000UL, 16U, &v) == AD5941_ERR_PARAM);
    CHECK(ad5941_reg_read(&sim_port, AD5941_CHIPID_ADDR, 24U, &v) == AD5941_ERR_PARAM);
    CHECK(ad5941_reg_write(&sim_port, AD5941_CHIPID_ADDR, 16U, 0x10000UL) == AD5941_ERR_PARAM);

    sim_port.fail_after_setaddr = sim_port.accesses + 1; /* next access fails after SETADDR */
    CHECK(ad5941_reg_read(&sim_port, AD5941_ADIID_ADDR, 16U, &v) == AD5941_PORT_ERR_BUS);
    CHECK(sim_port.locked == 0);

    sim_port.fail_after_setaddr = 0;
    sim_port.adiid = 0x1234U;
    CHECK(ad5941_init(&sim_port, &opt, &id) == AD5941_ERR_ID && id.adiid == 0x1234U);

    printf(failures == 0 ? "ad5941 demo host test: OK\n" : "ad5941 demo host test: %d failure(s)\n", failures);
    return failures == 0 ? 0 : 1;
}
