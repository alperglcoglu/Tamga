/*
 * ad5941_regs_port.h: port API used by ad5941_regs.h. Only prototypes: the implementation belongs to the
 * target project (SPI/I2C driver, chip select, locking). Generated from codegen.port of the project config.
 *
 * Contract: one register access = one port call, indivisible. The number of chip-select cycles inside
 * the call is device-specific; document it, with its source, next to the implementation. The status
 * code is returned to the caller unchanged.
 */
#ifndef AD5941_REGS_PORT_H_
#define AD5941_REGS_PORT_H_

#include <stdint.h>

struct ad5941_port; /* defined by the port implementation */

/* Reads one register: one call is one indivisible register access. Returns status_ok (0) on success; any other value is a port error and is returned unchanged. */
int32_t ad5941_port_read_reg(struct ad5941_port * ctx, uint32_t addr, uint8_t addr_width_bits, uint32_t *value, uint8_t data_width_bits);

/* Writes one register: one call is one indivisible register access. */
int32_t ad5941_port_write_reg(struct ad5941_port * ctx, uint32_t addr, uint8_t addr_width_bits, uint32_t value, uint8_t data_width_bits);

#endif /* AD5941_REGS_PORT_H_ */
