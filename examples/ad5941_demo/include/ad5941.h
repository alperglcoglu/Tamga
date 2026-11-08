/*
 * ad5941.h: platform-independent AD5941 register access layer and chip identification.
 *
 * Register addresses, widths and field masks come from the generated ad5941_regs.h (every constant
 * carries its source); all bus traffic goes through the port contract in ad5941_port.h.
 */
#ifndef AD5941_H_
#define AD5941_H_

#include <stdint.h>

#include "ad5941_port.h"
#include "ad5941_regs.h"

/* Driver status codes: the port's codes (AD5941_PORT_*) pass through unchanged; these add the driver's. */
#define AD5941_OK AD5941_PORT_OK
#define AD5941_ERR_PARAM (-10) /* argument outside what the data sheet allows */
#define AD5941_ERR_ID (-11)    /* identification registers do not hold the documented values */

/* [AD5940/AD5941 datasheet Rev. G, s. 28, Table 12] ADIID: "Always equal to 0x4144." */
#define AD5941_ADIID_EXPECTED 0x4144U
/* [AD5940/AD5941 datasheet Rev. G, s. 28, Table 13] CHIPID bits [15:4] Part ID, reset 0x550 */
#define AD5941_PARTID_EXPECTED 0x550U

/* Identification read by ad5941_init(). */
struct ad5941_id {
    uint16_t adiid;    /* ADIID register */
    uint16_t chipid;   /* CHIPID register */
    uint16_t part_id;  /* CHIPID[15:4] */
    uint8_t revision;  /* CHIPID[3:0], silicon revision (reported, not checked) */
};

/* Options of ad5941_init(); the attempt count is the caller's choice (the data sheet gives no maximum
 * wake-up time, only the typical tWK used as the poll interval). */
struct ad5941_init_options {
    uint8_t hardware_reset; /* pulse the reset pin first (if the port has one) */
    uint8_t id_attempts;    /* ADIID reads before giving up, >= 1 */
};

/* Generic register access: address and width as in ad5941_regs.h (<NAME>_ADDR, <NAME>_WIDTH). The width
 * must be 16 or 32 and the address must fit the 16-bit address phase [s. 104]; otherwise AD5941_ERR_PARAM. */
int32_t ad5941_reg_read(struct ad5941_port *port, uint32_t addr, uint8_t width_bits, uint32_t *value);
int32_t ad5941_reg_write(struct ad5941_port *port, uint32_t addr, uint8_t width_bits, uint32_t value);
/* Read-modify-write: (reg & ~mask) | (value & mask). Two port calls; not atomic on the device. */
int32_t ad5941_reg_update(struct ad5941_port *port, uint32_t addr, uint8_t width_bits, uint32_t mask, uint32_t value);

/* Optional hardware reset, then read and check ADIID and CHIPID. On AD5941_ERR_ID, *id holds what was read. */
int32_t ad5941_init(struct ad5941_port *port, const struct ad5941_init_options *options, struct ad5941_id *id);

#endif /* AD5941_H_ */
