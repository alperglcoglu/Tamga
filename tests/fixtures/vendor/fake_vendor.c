/* Synthetic vendor driver for tests. Every name and number is FAKE. */
#include "fake_afe.h"

static void Fake_CsLow(void) { }
static void Fake_CsHigh(void) { }
static unsigned long Fake_ReadWrite16B(unsigned long d) { return d; }
static unsigned long Fake_ReadWrite32B(unsigned long d) { return d; }

static void Fake_SpiWriteReg(unsigned short RegAddr, unsigned long RegData)
{
  Fake_CsLow();
  if((RegAddr>=0x1000)&&(RegAddr<=0x2FFF))   /* wide registers */
    Fake_ReadWrite32B(RegData);
  else
    Fake_ReadWrite16B(RegData);
  Fake_CsHigh();
}

static unsigned long Fake_SpiReadReg(unsigned short RegAddr)
{
  unsigned long data;
  if(RegAddr > 0x7fff)
  {
    return 0;  /* address limit check, not a width rule */
  }
  if(((RegAddr>=0x1000)&&(RegAddr<=0x2FFF)))
    data = Fake_ReadWrite32B(0);
  else
    data = Fake_ReadWrite16B(0);
  return data;
}
