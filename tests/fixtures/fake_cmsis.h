/* Synthetic CMSIS-style device header for tests. Every name and address is FAKE. */
#include <stdint.h>
#define __I  volatile const
#define __O  volatile
#define __IO volatile

typedef struct
{
  __IO uint32_t FKCR1;        /*!< Fake control register 1,   Address offset: 0x00 */
  __IO uint16_t FKCR2;        /*!< Fake control register 2,   Address offset: 0x04 */
       uint16_t RESERVED0;    /*!< Reserved,                  0x06 */
  __I  uint32_t FKSR;         /*!< Fake status register,      Address offset: 0x08 */
  __IO uint32_t FKCCR[3];     /*!< Fake compare registers,    Address offset: 0x0C */
  __O  uint32_t FKDR;         /*!< Fake data register,        Address offset: 0x14 */
} FKTIM_TypeDef;

typedef struct
{
  __IO uint32_t FKODR;        /*!< Fake output data,          Address offset: 0x04 */
} FKPORT_TypeDef;

#define FKPERIPH_BASE        (0x4C000000UL)
#define FKTIM2_BASE          (FKPERIPH_BASE + 0x0400UL)
#define FKTIM3_BASE          (FKPERIPH_BASE + 0x0800UL)
#define FKTIM2               ((FKTIM_TypeDef *) FKTIM2_BASE)
#define FKTIM3               ((FKTIM_TypeDef *) FKTIM3_BASE)

#define FKTIM_FKCR1_FKCEN_Pos      (0U)
#define FKTIM_FKCR1_FKCEN_Msk      (0x1UL << FKTIM_FKCR1_FKCEN_Pos)
#define FKTIM_FKCR1_FKCKD_Pos      (8U)
#define FKTIM_FKCR1_FKCKD_Msk      (0x3UL << FKTIM_FKCR1_FKCKD_Pos)
#define FKTIM_FKSR_FKUIF_Pos       (0U)
#define FKTIM_FKSR_FKUIF_Msk       (0x1UL << FKTIM_FKSR_FKUIF_Pos)
