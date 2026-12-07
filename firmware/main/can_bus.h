#pragma once
#include <stdint.h>
#include <stdbool.h>
#include "esp_err.h"
#include "freertos/FreeRTOS.h"

typedef struct {
    uint32_t ts_us;
    uint32_t id;
    uint8_t  dlc;
    uint8_t  ext;
    uint8_t  data[8];
} can_frame_t;

typedef struct {
    uint8_t  state;        // twai_error_state_t: 0 active, 1 warning, 2 passive, 3 bus-off; 0xFF = not running
    uint8_t  listen_only;
    uint32_t bitrate;
    uint16_t tec, rec;
    uint32_t bus_errors;
    uint32_t rx_frames, rx_drops;
    uint32_t tx_ok, tx_fail, tx_rejected;
    uint8_t  tx_pending;   // accepted but not yet on the wire (stuck > 0 means nobody is ACKing)
} can_stats_t;

// Call from one task only (start, stop, send, recover).
esp_err_t can_bus_start(uint32_t bitrate, bool listen_only);
void      can_bus_stop(void);
esp_err_t can_bus_send(uint32_t id, bool ext, const uint8_t *data, uint8_t len);
void      can_bus_recover_if_off(void);

bool      can_bus_receive(can_frame_t *out, TickType_t wait);
void      can_bus_get_stats(can_stats_t *out);
