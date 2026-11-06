/* Synthetic ADI-style register header for tests. Every name, address and code is FAKE. */
#ifndef FAKE_AFE_H
#define FAKE_AFE_H

/* ============================================================================================================================
        FKAFE
   ============================================================================================================================ */
#define REG_FKAFE_FKAFECON_RESET             0x00080000            /*      Reset Value for FKAFECON  */
#define REG_FKAFE_FKAFECON                   0x00002000            /*  FKAFE Fake AFE Configuration */
#define REG_FKAFE_FKADCCON_RESET             0x00000000            /*      Reset Value for FKADCCON  */
#define REG_FKAFE_FKADCCON                   0x000021A8            /*  FKAFE Fake ADC Configuration */
#define REG_FKAFE_FKSEQ_TRIGSEL              0x00002040            /*  FKAFE Fake Sequencer Trigger Select */
#define REG_FKAFE_FKLPDAC                    0x00002100            /*  FKAFE Fake LPDAC Common */
#define REG_FKAFE_FKLPDAC0                   0x00002104            /*  FKAFE Fake LPDAC Channel 0 */
#define REG_FKAFE_FKLPDAC1                   0x00002108            /*  FKAFE Fake LPDAC Channel 1 */

/* ============================================================================================================================
        FKAFE Register BitMasks, Positions & Enumerations
   ============================================================================================================================ */
#define BITP_FKAFE_FKAFECON_FKTIAEN          11            /*  Fake TIA Enable */
#define BITP_FKAFE_FKAFECON_FKADCEN           7            /*  Fake ADC Power Enable */
#define BITP_FKAFE_FKAFECON_FKDACEN           6            /*  Fake DAC Enable */
#define BITM_FKAFE_FKAFECON_FKTIAEN          0x00000800    /*  Fake TIA Enable */
#define BITM_FKAFE_FKAFECON_FKADCEN          0x00000080    /*  Fake ADC Power Enable */
#define BITM_FKAFE_FKAFECON_FKDACEN          (_ADI_MSK_3(0x00000040,0x00000040U, uint32_t  ))    /*  Fake DAC Enable */
#define ENUM_FKAFE_FKAFECON_DACOFF           (_ADI_MSK_3(0x00000000,0x00000000U, uint32_t  ))    /*  FKDACEN: DAC off */
#define ENUM_FKAFE_FKAFECON_DACON            (_ADI_MSK_3(0x00000040,0x00000040U, uint32_t  ))    /*  FKDACEN: DAC on */
#define BITP_FKAFE_FKADCCON_FKMUXSELP         0            /*  Fake positive mux select */
#define BITM_FKAFE_FKADCCON_FKMUXSELP        0x0000003F    /*  Fake positive mux select */
#define BITP_FKAFE_FKSEQ_TRIGSEL_FKSRC        0            /*  Fake trigger source */
#define BITM_FKAFE_FKSEQ_TRIGSEL_FKSRC       0x00000003    /*  Fake trigger source */
#define BITP_FKAFE_FKGHOST_FKBIT              2            /*  Field of a register without address */
#define BITM_FKAFE_FKADCCON_FKBROKEN         0x00000005    /*  Non-contiguous mask */

/* ============================================================================================================================
        FKGPIO
   ============================================================================================================================ */
#define REG_FKGPIO_FKGP0CON_RESET            0x00000000            /*      Reset Value for FKGP0CON  */
#define REG_FKGPIO_FKGP0CON                  0x00000000            /*  FKGPIO Fake GPIO Port 0 Configuration */
#define BITP_FKGPIO_FKGP0CON_FKPIN0CFG        0            /*  Fake pin 0 function */
#define BITM_FKGPIO_FKGP0CON_FKPIN0CFG       0x00000003    /*  Fake pin 0 function */

#define SPICMD_SETADDR    0x11      /**< fake: set register address */
#define SPICMD_READREG    0x12      /**< fake: read register */
#define SPICMD_WRITEREG   0x13      /**< fake: write register */

#define FAKE_LIBRARY_CONSTANT  42   /* not a register macro */
#define FAKE_FN(x)  ((x) + 1)

#endif /* FAKE_AFE_H */
