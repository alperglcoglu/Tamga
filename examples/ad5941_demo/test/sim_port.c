/*
 * sim_port.c: host simulation of the port contract for the demo test (no hardware).
 * The simulated device answers with the documented identification values:
 * ADIID 0x4144 [datasheet Rev. G, s. 28, Table 12], CHIPID reset 0x5502 [s. 28, Table 13].
 * It checks the contract: every register access inside lock/unlock, 16-bit address phase, 16/32-bit data.
 */
#include <stdio.h>

#include "ad5941_port.h"

struct ad5941_port {
    int locked;
    int accesses;
    int violations;
    int fail_after_setaddr; /* > 0: the n-th access fails after its SETADDR transaction */
    int reset_asserted;
    unsigned delay_us_total;
    uint16_t adiid;
    uint16_t chipid;
};

struct ad5941_port sim_port = {0, 0, 0, 0, 0, 0U, 0x4144U, 0x5502U};

void ad5941_port_lock(struct ad5941_port *ctx) { ctx->locked++; }
void ad5941_port_unlock(struct ad5941_port *ctx) { ctx->locked--; }

int32_t ad5941_port_delay_us(struct ad5941_port *ctx, uint32_t microseconds)
{
    ctx->delay_us_total += (unsigned)microseconds;
    return AD5941_PORT_OK;
}

int32_t ad5941_port_delay_ms(struct ad5941_port *ctx, uint32_t milliseconds)
{
    ctx->delay_us_total += (unsigned)(milliseconds * 1000U);
    return AD5941_PORT_OK;
}

int32_t ad5941_port_reset_pin(struct ad5941_port *ctx, uint8_t asserted)
{
    ctx->reset_asserted = asserted;
    return AD5941_PORT_OK;
}

int32_t ad5941_port_wait_irq(struct ad5941_port *ctx, uint32_t timeout_ms)
{
    (void)ctx;
    (void)timeout_ms;
    return AD5941_PORT_ERR_TIMEOUT;
}

int32_t ad5941_port_set_irq_callback(struct ad5941_port *ctx, ad5941_irq_callback callback, void *user)
{
    (void)ctx;
    (void)callback;
    (void)user;
    return AD5941_PORT_ERR_BUS;
}

static int32_t access(struct ad5941_port *ctx, uint32_t addr, uint8_t addr_width_bits, uint8_t data_width_bits)
{
    ad5941_port_lock(ctx);
    ctx->accesses++;
    if (addr_width_bits != 16U || (data_width_bits != 16U && data_width_bits != 32U) || addr > 0xFFFFU) {
        ctx->violations++;
    }
    /* transaction a): SETADDR + address; then b) */
    if (ctx->fail_after_setaddr == ctx->accesses) {
        ad5941_port_unlock(ctx);
        return AD5941_PORT_ERR_BUS;
    }
    return AD5941_PORT_OK;
}

int32_t ad5941_port_read_reg(struct ad5941_port *ctx, uint32_t addr, uint8_t addr_width_bits, uint32_t *value,
                             uint8_t data_width_bits)
{
    int32_t status = access(ctx, addr, addr_width_bits, data_width_bits);
    if (status != AD5941_PORT_OK) {
        return status;
    }
    *value = (addr == 0x400U) ? ctx->adiid : (addr == 0x404U) ? ctx->chipid : 0U;
    ad5941_port_unlock(ctx);
    return AD5941_PORT_OK;
}

int32_t ad5941_port_write_reg(struct ad5941_port *ctx, uint32_t addr, uint8_t addr_width_bits, uint32_t value,
                              uint8_t data_width_bits)
{
    int32_t status = access(ctx, addr, addr_width_bits, data_width_bits);
    (void)value;
    if (status != AD5941_PORT_OK) {
        return status;
    }
    ad5941_port_unlock(ctx);
    return AD5941_PORT_OK;
}
