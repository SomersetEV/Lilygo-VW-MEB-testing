#pragma once
// LilyGo T-CAN485 pin map (from silent-classic-can-tool).
#include "driver/gpio.h"

#define BOARD_CAN_TX_PIN     GPIO_NUM_27
#define BOARD_CAN_RX_PIN     GPIO_NUM_26
// Both are needed to TRANSMIT (and so to ACK the slave board's frames).
#define BOARD_CAN_5V_EN_PIN  GPIO_NUM_16   // high = 5 V boost on
#define BOARD_CAN_SE_PIN     GPIO_NUM_23   // low  = high-speed (normal) mode
