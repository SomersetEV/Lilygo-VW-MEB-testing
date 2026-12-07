/*
 * Runs the REAL canbridge code on the PC. The three .c files are included, not
 * linked, so their static variables (cell voltages etc.) can be read out.
 */
#include <string.h>
#include "meb_bms.c"
#include "soc.c"
#include "simpbms_tx.c"

#define API __declspec(dllexport)

#define TXQ 256
static struct { uint8_t bus; CAN_FRAME f; } txq[TXQ];
static unsigned txHead, txTail;

CQ_STATUS PushCan(uint8_t canNum, uint8_t TxRx, CAN_FRAME *frame)
{
    unsigned next = (txHead + 1) % TXQ;
    if (TxRx != CAN_TX) return CQ_IGNORED;
    if (next == txTail) return CQ_FULL;
    txq[txHead].bus = canNum;
    txq[txHead].f = *frame;
    txHead = next;
    return CQ_OK;
}

API void hb_init(void)
{
    txHead = txTail = 0;
    meb_init();
    soc_init();
}

API void hb_rx(uint32_t id, int ext, int dlc, const uint8_t *data, uint32_t now)
{
    CAN_FRAME f;
    memset(&f, 0, sizeof(f));
    f.ID = id;
    f.ide = (uint8_t)ext;
    f.dlc = (uint8_t)dlc;
    memcpy(f.data, data, dlc > 8 ? 8 : dlc);
    meb_handle_rx(&f, now);
}

/* the 100 ms block of main.c, in the same order */
API void hb_task(uint32_t now, int balance)
{
    uint8_t alive;

    meb_task(now);
    alive = meb_alive(now);
    soc_task(now, alive, meb_stats());
    meb_balance(BALANCE_ENABLE && alive && balance);
    simpbms_send(now);
}

API int  hb_alive(uint32_t now) { return meb_alive(now); }
API int  hb_num_cmus(void)      { return NUM_CMUS; }
API int  hb_cells_per_cmu(void) { return CELLS_PER_CMU; }
API int  hb_timeout_ms(void)    { return CMU_TIMEOUT_MS; }
API void hb_stats(float *o)
{
    o[0] = stats.minCellMv;  o[1] = stats.maxCellMv; o[2] = stats.packMv;
    o[3] = stats.lowTempC;   o[4] = stats.highTempC;
    o[5] = stats.chargeLimitA; o[6] = stats.dischargeLimitA;
}
API void hb_cells(float *mv, uint8_t *seen)
{
    memcpy(mv, cellMv, sizeof(cellMv));
    memcpy(seen, cellSeen, sizeof(cellSeen));
}
API void hb_temps(float *c, uint8_t *seen)
{
    memcpy(c, tempsC, sizeof(tempsC));
    memcpy(seen, tempSeen, sizeof(tempSeen));
}
API int hb_pop_tx(int *bus, uint32_t *id, int *ext, uint8_t *data)
{
    if (txHead == txTail) return 0;
    *bus = txq[txTail].bus;
    *id = txq[txTail].f.ID;
    *ext = txq[txTail].f.ide;
    memcpy(data, txq[txTail].f.data, 8);
    txTail = (txTail + 1) % TXQ;
    return 1;
}
