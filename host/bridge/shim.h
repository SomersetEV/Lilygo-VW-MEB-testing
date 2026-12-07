/*
 * Force-included before the canbridge sources (gcc -include). Defining the
 * include guard makes their #include "can.h" skip the real header, which would
 * drag in the whole STM32 HAL. Everything else is the canbridge's own code.
 */
#ifndef SHIM_H
#define SHIM_H
#define __CAN_H__
#include <stdint.h>

#define MYCAN1 0
#define MYCAN2 1
#define CAN_TX 0
#define CAN_RX 1

/* copied from STM32-canbridge/source/Inc/can.h */
typedef struct
{
    uint32_t ID;
    uint8_t  dlc;
    uint8_t  ide;
    uint8_t  rtr;
    uint8_t  pad;
    uint8_t  data[8];
} CAN_FRAME;

typedef enum { CQ_OK, CQ_FULL, CQ_EMPTY, CQ_IGNORED } CQ_STATUS;

CQ_STATUS PushCan(uint8_t canNum, uint8_t TxRx, CAN_FRAME *frame);
#endif
