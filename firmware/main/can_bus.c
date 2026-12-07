// TWAI bring-up, adapted from silent-classic-can-tool/main/can_bus.c.
#include "can_bus.h"
#include "board.h"

#include "esp_twai.h"
#include "esp_twai_onchip.h"
#include "esp_timer.h"
#include "esp_attr.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include <string.h>

#define TX_QUEUE_DEPTH 16
#define TX_RING        32     // must exceed TX_QUEUE_DEPTH + 1, see can_bus_send()
#define RX_QUEUE_DEPTH 512

static twai_node_handle_t s_node;
static QueueHandle_t      s_rx_queue;
static uint32_t           s_bitrate;
static bool               s_listen_only;

static volatile uint32_t  s_rx_frames, s_rx_drops, s_tx_ok, s_tx_fail;
static uint32_t           s_tx_rejected;

static struct { twai_frame_t f; uint8_t buf[8]; } s_ring[TX_RING];
static unsigned           s_ring_next;

static bool IRAM_ATTR rx_done_cb(twai_node_handle_t handle,
                                 const twai_rx_done_event_data_t *edata, void *user_ctx)
{
    uint8_t buf[8] = {0};
    twai_frame_t rx = { .buffer = buf, .buffer_len = sizeof(buf) };
    if (twai_node_receive_from_isr(handle, &rx) != ESP_OK) return false;
    if (rx.header.rtr) return false;

    can_frame_t f = {
        .ts_us = (uint32_t)esp_timer_get_time(),
        .id    = rx.header.id,
        .dlc   = (uint8_t)(rx.header.dlc < 8 ? rx.header.dlc : 8),
        .ext   = rx.header.ide,
    };
    for (int i = 0; i < 8; i++) f.data[i] = buf[i];

    s_rx_frames = s_rx_frames + 1;
    BaseType_t woken = pdFALSE;
    if (xQueueSendFromISR(s_rx_queue, &f, &woken) != pdTRUE) s_rx_drops = s_rx_drops + 1;
    return woken == pdTRUE;
}

static bool IRAM_ATTR tx_done_cb(twai_node_handle_t handle,
                                 const twai_tx_done_event_data_t *edata, void *user_ctx)
{
    if (edata->is_tx_success) s_tx_ok = s_tx_ok + 1;
    else                      s_tx_fail = s_tx_fail + 1;
    return false;
}

static void transceiver_enable(void)
{
    static bool done = false;
    if (done) return;
    gpio_config_t io = {
        .pin_bit_mask = (1ULL << BOARD_CAN_5V_EN_PIN) | (1ULL << BOARD_CAN_SE_PIN),
        .mode         = GPIO_MODE_OUTPUT,
    };
    gpio_config(&io);
    gpio_set_level(BOARD_CAN_5V_EN_PIN, 1);
    gpio_set_level(BOARD_CAN_SE_PIN, 0);
    vTaskDelay(pdMS_TO_TICKS(20));   // let the boost rail come up
    done = true;
}

esp_err_t can_bus_start(uint32_t bitrate, bool listen_only)
{
    if (s_node) return ESP_ERR_INVALID_STATE;
    transceiver_enable();
    if (!s_rx_queue) s_rx_queue = xQueueCreate(RX_QUEUE_DEPTH, sizeof(can_frame_t));
    if (!s_rx_queue) return ESP_ERR_NO_MEM;

    twai_onchip_node_config_t cfg = {
        .io_cfg = {
            .tx                = BOARD_CAN_TX_PIN,
            .rx                = BOARD_CAN_RX_PIN,
            .quanta_clk_out    = -1,
            .bus_off_indicator = -1,
        },
        .bit_timing     = { .bitrate = bitrate },
        .fail_retry_cnt = -1,         // keep retrying, like the STM32's AutoRetransmission
        .intr_priority  = 3,
        .tx_queue_depth = TX_QUEUE_DEPTH,
        .flags          = { .enable_listen_only = listen_only },
    };
    esp_err_t err = twai_new_node_onchip(&cfg, &s_node);
    if (err != ESP_OK) { s_node = NULL; return err; }

    // No acceptance filter on purpose. The default passes standard AND extended
    // IDs; on this chip setting one restricts reception to a single ID type.
    twai_event_callbacks_t cbs = { .on_rx_done = rx_done_cb, .on_tx_done = tx_done_cb };
    err = twai_node_register_event_callbacks(s_node, &cbs, NULL);
    if (err == ESP_OK) err = twai_node_enable(s_node);
    if (err != ESP_OK) {
        twai_node_delete(s_node);
        s_node = NULL;
        return err;
    }
    s_bitrate = bitrate;
    s_listen_only = listen_only;
    return ESP_OK;
}

void can_bus_stop(void)
{
    if (!s_node) return;
    twai_node_disable(s_node);   // fails harmlessly if already bus-off
    twai_node_delete(s_node);
    s_node = NULL;
}

esp_err_t can_bus_send(uint32_t id, bool ext, const uint8_t *data, uint8_t len)
{
    if (!s_node) return ESP_ERR_INVALID_STATE;
    if (len > 8) return ESP_ERR_INVALID_SIZE;

    // The driver queues a POINTER and reads it when the frame is sent, so every
    // pending frame needs its own storage. The slot only advances on success,
    // so a full queue can never wrap round onto a frame still in use.
    unsigned slot = s_ring_next;
    memset(s_ring[slot].buf, 0, 8);
    if (len) memcpy(s_ring[slot].buf, data, len);
    s_ring[slot].f = (twai_frame_t){
        .header     = { .id = id, .ide = ext, .dlc = len },
        .buffer     = s_ring[slot].buf,
        .buffer_len = len,
    };
    esp_err_t err = twai_node_transmit(s_node, &s_ring[slot].f, 0);
    if (err == ESP_OK) s_ring_next = (slot + 1) % TX_RING;
    else               s_tx_rejected++;
    return err;
}

void can_bus_recover_if_off(void)
{
    twai_node_status_t st = {0};
    if (s_node && twai_node_get_info(s_node, &st, NULL) == ESP_OK && st.state == TWAI_ERROR_BUS_OFF)
        twai_node_recover(s_node);
}

bool can_bus_receive(can_frame_t *out, TickType_t wait)
{
    return xQueueReceive(s_rx_queue, out, wait) == pdTRUE;
}

void can_bus_get_stats(can_stats_t *out)
{
    *out = (can_stats_t){
        .state       = 0xFF,
        .listen_only = s_listen_only,
        .bitrate     = s_bitrate,
        .rx_frames   = s_rx_frames,
        .rx_drops    = s_rx_drops,
        .tx_ok       = s_tx_ok,
        .tx_fail     = s_tx_fail,
        .tx_rejected = s_tx_rejected,
    };
    twai_node_status_t st = {0};
    twai_node_record_t rec = {0};
    if (s_node && twai_node_get_info(s_node, &st, &rec) == ESP_OK) {
        out->state      = (uint8_t)st.state;
        out->tec        = st.tx_error_count;
        out->rec        = st.rx_error_count;
        out->bus_errors = rec.bus_err_num;
        out->tx_pending = (uint8_t)(TX_QUEUE_DEPTH - st.tx_queue_remaining);
    }
}
