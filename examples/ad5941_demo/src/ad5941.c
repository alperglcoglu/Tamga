/*
 * ad5941.c: platform-independent AD5941 register access layer and chip identification.
 * Sources of every value: see ad5941.h, ad5941_port.h and the generated ad5941_regs.h.
 */
#include "ad5941.h"

#include <stddef.h>

static int32_t check_access(uint32_t addr, uint8_t width_bits)
{
    /* [AD5940/AD5941 datasheet Rev. G, s. 104] 16-bit address; 16-bit or 32-bit data */
    if ((addr > 0xFFFFUL) || ((width_bits != 16U) && (width_bits != 32U))) {
        return AD5941_ERR_PARAM;
    }
    return AD5941_OK;
}

int32_t ad5941_reg_read(struct ad5941_port *port, uint32_t addr, uint8_t width_bits, uint32_t *value)
{
    int32_t status;
    if ((port == NULL) || (value == NULL)) {
        return AD5941_ERR_PARAM;
    }
    status = check_access(addr, width_bits);
    if (status != AD5941_OK) {
        return status;
    }
    return ad5941_port_read_reg(port, addr, AD5941_ADDR_WIDTH_BITS, value, width_bits);
}

int32_t ad5941_reg_write(struct ad5941_port *port, uint32_t addr, uint8_t width_bits, uint32_t value)
{
    int32_t status;
    if (port == NULL) {
        return AD5941_ERR_PARAM;
    }
    status = check_access(addr, width_bits);
    if (status != AD5941_OK) {
        return status;
    }
    if ((width_bits == 16U) && (value > 0xFFFFUL)) {
        return AD5941_ERR_PARAM;
    }
    return ad5941_port_write_reg(port, addr, AD5941_ADDR_WIDTH_BITS, value, width_bits);
}

int32_t ad5941_reg_update(struct ad5941_port *port, uint32_t addr, uint8_t width_bits, uint32_t mask, uint32_t value)
{
    uint32_t reg = 0U;
    int32_t status = ad5941_reg_read(port, addr, width_bits, &reg);
    if (status != AD5941_OK) {
        return status;
    }
    reg = (reg & ~mask) | (value & mask);
    return ad5941_reg_write(port, addr, width_bits, reg);
}

static int32_t hardware_reset(struct ad5941_port *port)
{
    int32_t status = ad5941_port_reset_pin(port, 1U);
    if (status != AD5941_PORT_OK) {
        return AD5941_PORT_OK; /* no reset line: skip the hardware reset (see ad5941_port.h) */
    }
    status = ad5941_port_delay_us(port, AD5941_RESET_PULSE_MIN_US);
    if (status != AD5941_PORT_OK) {
        (void)ad5941_port_reset_pin(port, 0U);
        return status;
    }
    return ad5941_port_reset_pin(port, 0U);
}

int32_t ad5941_init(struct ad5941_port *port, const struct ad5941_init_options *options, struct ad5941_id *id)
{
    uint32_t raw = 0U;
    uint8_t attempt;
    int32_t status;
    if ((port == NULL) || (options == NULL) || (id == NULL) || (options->id_attempts == 0U)) {
        return AD5941_ERR_PARAM;
    }
    if (options->hardware_reset != 0U) {
        status = hardware_reset(port);
        if (status != AD5941_OK) {
            return status;
        }
    }
    status = AD5941_ERR_ID;
    for (attempt = 0U; attempt < options->id_attempts; attempt++) {
        status = ad5941_port_delay_us(port, AD5941_T_WAKEUP_TYP_US);
        if (status != AD5941_PORT_OK) {
            return status;
        }
        status = ad5941_reg_read(port, AD5941_ADIID_ADDR, (uint8_t)AD5941_ADIID_WIDTH, &raw);
        if ((status == AD5941_OK) && ((uint16_t)raw == AD5941_ADIID_EXPECTED)) {
            break;
        }
    }
    id->adiid = (uint16_t)raw;
    if (status != AD5941_OK) {
        return status;
    }
    if (id->adiid != AD5941_ADIID_EXPECTED) {
        return AD5941_ERR_ID;
    }
    status = ad5941_reg_read(port, AD5941_CHIPID_ADDR, (uint8_t)AD5941_CHIPID_WIDTH, &raw);
    if (status != AD5941_OK) {
        return status;
    }
    id->chipid = (uint16_t)raw;
    id->part_id = (uint16_t)((raw & AD5941_CHIPID_PARTID_MSK) >> AD5941_CHIPID_PARTID_POS);
    id->revision = (uint8_t)((raw & AD5941_CHIPID_REVISION_MSK) >> AD5941_CHIPID_REVISION_POS);
    return (id->part_id == AD5941_PARTID_EXPECTED) ? AD5941_OK : AD5941_ERR_ID;
}
