// USB-CAN adapter for bench testing VW MEB slave boards.
//
// Speaks GVRET on UART0 at 1 Mbaud, so SavvyCAN and host/gvret.py can both use
// it. One extra command, 0x40, returns bus state and error counters.
//
// Balance safety stop: if a balance command is active and the host goes quiet
// for HOST_TIMEOUT_MS (script crashed, USB pulled but board still powered),
// this sends the all-off frames itself.
#include "can_bus.h"

#include "driver/uart.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <string.h>

#define HOST_UART        UART_NUM_0
#define HOST_BAUD        1000000
#define HOST_TIMEOUT_MS  2000
#define STOP_REPEAT_MS   250
#define STOP_MIN_BURSTS  3

#define FW_BUILD         1
#define DEFAULT_BITRATE  500000

static volatile bool s_streaming;   // set once the host has sent 0xE7
static uint32_t s_bitrate = DEFAULT_BITRATE;
static bool     s_listen_only;

static uint32_t ms_now(void) { return (uint32_t)(esp_timer_get_time() / 1000); }

static void host_write(const uint8_t *p, size_t n) { uart_write_bytes(HOST_UART, p, n); }

static uint8_t *put32(uint8_t *p, uint32_t v)
{
    p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24;
    return p + 4;
}

// ── CAN -> host ───────────────────────────────────────────────────────────────

static void forward_task(void *arg)
{
    can_frame_t f;
    for (;;) {
        if (!can_bus_receive(&f, portMAX_DELAY) || !s_streaming) continue;
        uint8_t b[2 + 4 + 4 + 1 + 8 + 1], *p = b;
        *p++ = 0xF1;
        *p++ = 0;
        p = put32(p, f.ts_us);
        p = put32(p, f.id | (f.ext ? 0x80000000u : 0));
        *p++ = f.dlc;               // high nibble = bus 0
        memcpy(p, f.data, f.dlc);
        p += f.dlc;
        // GVRET's trailing byte is left out: SavvyCAN completes the frame on the
        // last data byte, and a 0 here would only be skipped while idle.
        host_write(b, p - b);       // one call, so messages never interleave
    }
}

// ── Balance safety stop ───────────────────────────────────────────────────────
// Balance IDs (bms_config/meb_bms.c): 0x1A55540A..1B and 0x1A5554AB..B0. Each CMU
// has two frames: cells 1-8, then cells 9-12 followed by four 0xFE bytes.

static uint64_t s_active;           // one bit per balance ID with a cell switched on
static bool     s_stopping;
static uint32_t s_stop_last, s_stop_tx_ok;
static unsigned s_stop_bursts, s_stop_frames;
static uint32_t s_stop_count;       // how often the safety stop has fired

static int balance_index(uint32_t id, bool ext)
{
    if (!ext) return -1;
    if (id >= 0x1A555400 && id <= 0x1A55541F) return (int)(id - 0x1A555400);
    if (id >= 0x1A5554A0 && id <= 0x1A5554BF) return (int)(id - 0x1A5554A0) + 32;
    return -1;
}

static bool is_balance_on(const uint8_t *d, uint8_t len)
{
    for (int k = 0; k < len; k++) if (d[k] != 0x00 && d[k] != 0xFE) return true;
    return false;
}

static void note_host_frame(uint32_t id, bool ext, bool on)
{
    int i = balance_index(id, ext);
    if (i < 0) return;
    if (on) s_active |= 1ULL << i;
    else    s_active &= ~(1ULL << i);
}

static void safety_stop_poll(uint32_t now, uint32_t last_host)
{
    bool quiet = (now - last_host) > HOST_TIMEOUT_MS;
    if (!quiet) { s_stopping = false; return; }   // the host is back in charge
    if (!s_active) return;

    can_stats_t st;
    can_bus_get_stats(&st);
    if (!s_stopping) {
        s_stopping = true;
        s_stop_count++;
        s_stop_bursts = s_stop_frames = 0;
        s_stop_tx_ok = st.tx_ok;
    } else if (now - s_stop_last < STOP_REPEAT_MS) {
        return;
    }
    // Finished only when every off frame queued was really sent (ACKed).
    if (s_stop_bursts >= STOP_MIN_BURSTS && st.tx_ok - s_stop_tx_ok >= s_stop_frames) {
        s_active = 0;
        s_stopping = false;
        return;
    }
    s_stop_last = now;
    s_stop_bursts++;
    for (int i = 0; i < 64; i++) {
        if (!(s_active & (1ULL << i))) continue;
        bool second = (i < 32) ? (i & 1) : !(i & 1);
        uint8_t off[8] = {0};
        if (second) memset(&off[4], 0xFE, 4);
        uint32_t id = i < 32 ? 0x1A555400u + i : 0x1A5554A0u + (i - 32);
        if (can_bus_send(id, true, off, 8) == ESP_OK) s_stop_frames++;
    }
}

// ── Host -> adapter ───────────────────────────────────────────────────────────

static void reply_status(void)
{
    can_stats_t st;
    can_bus_get_stats(&st);
    uint8_t b[64], *p = b;
    *p++ = 0xF1;
    *p++ = 0x40;
    *p++ = 0;                       // payload length, filled in below
    *p++ = st.state;
    *p++ = st.listen_only;
    *p++ = st.tx_pending;
    p = put32(p, st.bitrate);
    *p++ = st.tec; *p++ = st.tec >> 8;
    *p++ = st.rec; *p++ = st.rec >> 8;
    p = put32(p, st.bus_errors);
    p = put32(p, st.rx_frames);
    p = put32(p, st.rx_drops);
    p = put32(p, st.tx_ok);
    p = put32(p, st.tx_fail);
    p = put32(p, st.tx_rejected);
    p = put32(p, s_stop_count);
    p[0] = FW_BUILD & 0xFF; p[1] = FW_BUILD >> 8; p += 2;
    b[2] = (uint8_t)(p - b - 3);
    host_write(b, p - b);
}

static void set_bus(uint32_t word)
{
    if (!word) return;
    uint32_t rate = word & 0xFFFFF;
    bool listen = false, enabled = true;
    if (word & 0x80000000u) {
        enabled = word & 0x40000000u;
        listen  = word & 0x20000000u;
    }
    if (!enabled || rate < 25000 || rate > 1000000) return;
    if (rate == s_bitrate && listen == s_listen_only) return;
    can_bus_stop();
    if (can_bus_start(rate, listen) == ESP_OK) {
        s_bitrate = rate;
        s_listen_only = listen;
    } else {
        can_bus_start(s_bitrate, s_listen_only);
    }
}

// Payload bytes that follow each opcode; -1 = variable (CAN frame), 0 = none.
static int payload_len(uint8_t op)
{
    switch (op) {
    case 0:  return -1;
    case 4:  return 1;
    case 5:  return 9;
    case 8:  return 1;
    case 10: return 1;
    case 14: return 13;
    default: return 0;
    }
}

static void run_command(uint8_t op, const uint8_t *d)
{
    uint8_t b[24] = { 0xF1, op };
    uint8_t *p = b + 2;
    switch (op) {
    case 0: {
        uint32_t id = d[0] | d[1] << 8 | d[2] << 16 | (uint32_t)d[3] << 24;
        bool ext = id & 0x80000000u;
        uint8_t len = d[5] & 0xF;
        id &= 0x1FFFFFFF;
        if (len > 8) return;
        // An "on" is tracked even if refused (harmless), but an "off" only counts
        // once accepted, or a full queue could hide a cell that is still bleeding.
        bool on = is_balance_on(&d[6], len);
        if (can_bus_send(id, ext, &d[6], len) == ESP_OK || on) note_host_frame(id, ext, on);
        return;
    }
    case 1:                         // time sync
        p = put32(p, (uint32_t)esp_timer_get_time());
        break;
    case 5:                         // set up buses (bus 0 only)
        set_bus(d[0] | d[1] << 8 | d[2] << 16 | (uint32_t)d[3] << 24);
        return;
    case 6:                         // bus parameters
        *p++ = 1 | (s_listen_only ? 0x10 : 0);
        p = put32(p, s_bitrate);
        *p++ = 0;
        p = put32(p, 0);
        break;
    case 7:                         // device info
        *p++ = FW_BUILD & 0xFF;
        *p++ = FW_BUILD >> 8;
        p += 4;
        break;
    case 9:                         // alive check
        *p++ = 0xDE;
        *p++ = 0xAD;
        break;
    case 12:                        // number of buses
        *p++ = 1;
        break;
    case 13:                        // extended buses: none
        p += 15;
        break;
    case 0x40:
        reply_status();
        return;
    default:
        return;
    }
    host_write(b, p - b);
}

static void parse_byte(uint8_t c)
{
    static enum { IDLE, OPCODE, PAYLOAD } state = IDLE;
    static uint8_t op, buf[32];
    static int have, need;

    switch (state) {
    case IDLE:
        if (c == 0xF1) state = OPCODE;
        else if (c == 0xE7) s_streaming = true;
        return;
    case OPCODE:
        op = c;
        have = 0;
        need = payload_len(op);
        if (need == 0) { state = IDLE; run_command(op, buf); }
        else state = PAYLOAD;
        return;
    case PAYLOAD:
        buf[have++] = c;
        if (need < 0 && have == 6) {          // CAN frame: now the length is known
            uint8_t len = buf[5] & 0xF;
            if (len > 8) { state = IDLE; return; }
            need = 6 + len + 1;               // + trailing byte
        }
        if (need > 0 && have >= need) { state = IDLE; run_command(op, buf); }
        return;
    }
}

void app_main(void)
{
    uart_config_t uc = {
        .baud_rate = HOST_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity    = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
    };
    ESP_ERROR_CHECK(uart_driver_install(HOST_UART, 4096, 16384, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(HOST_UART, &uc));
    ESP_ERROR_CHECK(uart_set_pin(HOST_UART, 1, 3, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));

    ESP_ERROR_CHECK(can_bus_start(s_bitrate, s_listen_only));
    xTaskCreatePinnedToCore(forward_task, "forward", 4096, NULL, 10, NULL, 1);

    uint32_t last_host = ms_now(), last_check = 0;
    uint8_t rx[256];
    for (;;) {
        // Small wait: this loop also runs the safety stop.
        int n = uart_read_bytes(HOST_UART, rx, 1, pdMS_TO_TICKS(10));
        if (n == 1) {
            size_t more = 0;
            uart_get_buffered_data_len(HOST_UART, &more);
            if (more > sizeof(rx) - 1) more = sizeof(rx) - 1;
            if (more) n += uart_read_bytes(HOST_UART, rx + 1, more, 0);
            for (int i = 0; i < n; i++) parse_byte(rx[i]);
            last_host = ms_now();
        }
        uint32_t now = ms_now();
        safety_stop_poll(now, last_host);
        if (now - last_check > 200) {
            last_check = now;
            can_bus_recover_if_off();
        }
    }
}
