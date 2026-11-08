/*
 * ad5941_port.h: port contract of the platform-independent AD5941 driver.
 *
 * The driver never touches an MCU peripheral. Everything that differs from MCU to MCU is behind the
 * functions below; the target project implements them (SPI peripheral, GPIO, timer, RTOS). The register
 * read/write prototypes themselves are generated in ad5941_regs_port.h (register_generate_header, from
 * codegen.port of examples/ad5941_demo/tamga.yaml) and included here.
 *
 * Every number below comes from a source, cited next to it. A behaviour the data sheet does not state is
 * marked FACT_MISSING and left to the port implementation; no value is invented for it.
 *
 * ---------------------------------------------------------------------------------------------------
 * 1. One register access = one port call, indivisible
 *    ad5941_port_read_reg() / ad5941_port_write_reg() perform one complete register access. For the AD5941
 *    that is TWO SPI transactions [AD5940/AD5941 datasheet Rev. G, s. 104]:
 *      a) CS low, command SPICMD_SETADDR, 16-bit register address, CS high;
 *      b) CS low, command SPICMD_READREG + one dummy byte + 16/32 data bits (read), or
 *         command SPICMD_WRITEREG + 16/32 data bits (write), CS high.
 *    Between a) and b) CS must stay high for at least t10 [s. 17, Table 4].
 *
 * 2. Chip select is managed by the port, inside the call. The driver never drives CS. CS is active (low)
 *    for the whole of each of the two transactions and released between them, as required above. A
 *    transfer while CS is low is a multiple of 8 SCLK cycles, MSB of every octet first [s. 104].
 *
 * 3. Atomicity. The pair a)+b) must not be split: an interrupt or another task issuing its own SETADDR
 *    in between would redirect b) to another register. The port therefore calls ad5941_port_lock() before
 *    a) and ad5941_port_unlock() after b) (critical section / mutex). Without an RTOS and without SPI
 *    use from interrupts both hooks may be empty. A driver-level read-modify-write is two port calls and
 *    is NOT atomic on the device; callers that share a register serialize at their level.
 *
 * 4. Errors. Every port function returns an int32_t status: AD5941_PORT_OK on success, a negative code
 *    otherwise, passed to the caller unchanged. If a) succeeded and b) failed, the call returns the error
 *    and the device's address pointer is considered UNDEFINED: the port never caches the last address to
 *    skip SETADDR; every register access sends the address again. A transfer that does not complete
 *    within the port's own time limit returns AD5941_PORT_ERR_TIMEOUT (the limit is the port's choice:
 *    the data sheet gives none).
 *
 * 5. Delays, reset pin, interrupt pin: see the functions at the end. The reset pulse must be at least
 *    AD5941_RESET_PULSE_MIN_US long [s. 14, Table 1]. INT0 can be routed to GPIO0, GPIO3 or GPIO6 and INT1
 *    to GPIO4 or GPIO7 [s. 112], but the AD5941 has only GPIO0-GPIO2 [s. 122]: on the AD5941 only GPIO0
 *    (INT0) can signal an interrupt (DEVICE_SPECIFIC: GPIO3/4/6/7 exist on the AD5940 only).
 *
 * 6. Not in this contract yet (later layers build on it): fast FIFO reads (SPICMD_READFIFO, s. 104),
 *    interrupt handling (INTC registers, s. 112), the initialization sequence required after every reset
 *    [s. 29, Table 14] and measurement configuration. This demo implements register access and the chip
 *    ID check only.
 *
 * FACT_MISSING (not stated by the data sheet; decide in the port, do not assume):
 *    - SPI mode number: s. 17 states that MOSI/MISO are launched on the falling SCLK edge and sampled on
 *      the rising edge; the clock idle level (CPOL) is not stated.
 *    - byte order of 16/32-bit data words on the bus (only the bit order inside an octet is stated).
 *    - time from reset release until the first SPI access is accepted (only the wake-up time tWK is given,
 *      as a typical value, s. 17 Table 4).
 */
#ifndef AD5941_PORT_H_
#define AD5941_PORT_H_

#include <stdint.h>

#include "ad5941_regs_port.h"

/* Port status codes (a design choice of this driver, not device facts). */
#define AD5941_PORT_OK 0
#define AD5941_PORT_ERR_BUS (-1)     /* SPI transfer failed; after a failed b) the address pointer is undefined */
#define AD5941_PORT_ERR_TIMEOUT (-2) /* transfer or wait did not complete within the port's limit */

/* SPI command bytes, from platform_info (bus_protocol.command_codes). */
/* [ad5940.h:2952] */
#define AD5941_SPICMD_SETADDR 0x20U
/* [ad5940.h:2953] */
#define AD5941_SPICMD_READREG 0x6DU
/* [ad5940.h:2954] */
#define AD5941_SPICMD_WRITEREG 0x2DU
/* [ad5940.h:2955] */
#define AD5941_SPICMD_READFIFO 0x5FU /* not used yet: fast FIFO read is a later layer */

/* Timing facts the port implementation must respect. */
/* [AD5940/AD5941 datasheet Rev. G, s. 17, Table 4: t10] minimum CS high time, also between a) and b) */
#define AD5941_T_CS_HIGH_MIN_NS 80U
/* [AD5940/AD5941 datasheet Rev. G, s. 17, Table 4: t5] minimum SCLK period */
#define AD5941_T_SCLK_PERIOD_MIN_NS 80U
/* [AD5940/AD5941 datasheet Rev. G, s. 104] maximum SCLK frequency (platform.yaml bus_protocol.max_clock_hz) */
#define AD5941_SCLK_MAX_HZ 12500000UL
/* [AD5940/AD5941 datasheet Rev. G, s. 17, Table 4: tWK] wake-up time, TYPICAL (no maximum is given) */
#define AD5941_T_WAKEUP_TYP_US 22U
/* [AD5940/AD5941 datasheet Rev. G, s. 14, Table 1] minimum pulse width on the external reset pin */
#define AD5941_RESET_PULSE_MIN_US 1U

struct ad5941_port; /* defined by the port implementation */

/* Critical section around one register access (both SPI transactions). May be empty without an RTOS
 * and without SPI use from interrupt context. Must not fail. */
void ad5941_port_lock(struct ad5941_port *ctx);
void ad5941_port_unlock(struct ad5941_port *ctx);

/* Busy or sleeping wait; returns AD5941_PORT_OK or a port error. */
int32_t ad5941_port_delay_us(struct ad5941_port *ctx, uint32_t microseconds);
int32_t ad5941_port_delay_ms(struct ad5941_port *ctx, uint32_t milliseconds);

/* Reset pin (active low). A port without a reset line returns AD5941_PORT_ERR_BUS; the driver then skips
 * the hardware reset. */
int32_t ad5941_port_reset_pin(struct ad5941_port *ctx, uint8_t asserted);

/* Interrupt pin (GPIO0 = INT0 on the AD5941, see 5. above). Either wait for it ... */
int32_t ad5941_port_wait_irq(struct ad5941_port *ctx, uint32_t timeout_ms);
/* ... or register a callback run from the port's interrupt handler (keep it short; no SPI access in it
 * unless the lock hooks are interrupt-safe). Not used by this demo; for the later interrupt layer. */
typedef void (*ad5941_irq_callback)(void *user);
int32_t ad5941_port_set_irq_callback(struct ad5941_port *ctx, ad5941_irq_callback callback, void *user);

#endif /* AD5941_PORT_H_ */
