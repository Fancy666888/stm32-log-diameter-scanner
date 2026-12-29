#include "log_v1.h"
#include "motor_emm.h"
#include "test_config.h"

#define FRAME_MAX 256u
#define CACHE_SIZE 8u
#define DEVICE_ID "LOG_F103_8CH"
#if LOG_REAL_TRIAL_PARTIAL
#define FIRMWARE "1.1.3-PARTIAL"
#define REQUIRED_SENSOR_MASK 0u
#define ALLOWED_SENSOR_MASK 0xFDu
#elif LOG_REAL_TRIAL_7CH
#define FIRMWARE "1.1.3-7CH-TRIAL"
#define REQUIRED_SENSOR_MASK 0xFDu
#else
#define FIRMWARE "1.1.3-MOTOR"
#define REQUIRED_SENSOR_MASK 0xFFu
#endif
#ifndef ALLOWED_SENSOR_MASK
#define ALLOWED_SENSOR_MASK REQUIRED_SENSOR_MASK
#endif

typedef struct {
    uint32_t seq;
    char request[FRAME_MAX + 1], reply[FRAME_MAX + 1];
} CachedReply;
static CachedReply cache[CACHE_SIZE];
static unsigned cache_next, rx_count;
static char rx[FRAME_MAX + 1], tx[FRAME_MAX + 1];
static uint32_t session, tx_seq, control_high, last_rx, frame_started;
static uint8_t mask;
static int hw_fault, link_fault;

enum ScanState { IDLE, ARMED, MOVING, SETTLING, MEASURING, WAIT_DATA_ACK, FINISHING, FAULT };
static enum ScanState state;
static const char *fault_reason;
static uint8_t button_raw, button_stable;
static uint32_t button_changed[2];
static uint32_t scan_id, accepted_id, row, rows_acked, expected_rows, data_seq, end_seq;
static uint32_t points, repeats, timing_ms, settle_ms, speed_mrpm, closure;
static uint32_t move_started, move_limit, settling_at, acquired_at, retry_at, finish_at;
static uint32_t k, ch, rep;
static int last_k, acquisition_started, sensor_busy, preparing, terminal_sent;
static uint8_t data_quality, sensor_failures[8], data_retries, end_retries;
static const char *end_result, *end_reason;
static char data_wire[FRAME_MAX+1], end_wire[FRAME_MAX+1];


static unsigned length(const char *s) { unsigned n = 0; while (s[n]) ++n; return n; }
static int equal(const char *a, const char *b)
{ while (*a && *a == *b) { ++a; ++b; } return *a == *b; }
static void copy(char *dst, const char *src)
{ do { *dst++ = *src; } while (*src++); }
/* All callers append bounded constant tokens or uint32 decimals (<256 bytes). */
static void append(const char *s) { copy(tx + length(tx), s); }
static void decimal(uint32_t v)
{
    char digits[11]; unsigned n = 0;
    do { digits[n++] = (char)('0' + v % 10u); v /= 10u; } while (v);
    while (n) { char c[2]; c[0] = digits[--n]; c[1] = 0; append(c); }
}
static void field(uint32_t v) { append(","); decimal(v); }
static int uint_arg(const char *s, uint32_t *value)
{
    uint32_t v = 0; unsigned i;
    if (!s[0] || (s[0] == '0' && s[1])) return 0;
    for (i = 0; s[i]; ++i) {
        unsigned d = (unsigned)(s[i] - '0');
        if (d > 9u || v > (0xFFFFFFFFu - d) / 10u) return 0;
        v = v * 10u + d;
    }
    *value = v; return 1;
}
uint16_t log_v1_crc(const char *s, unsigned n)
{
    uint16_t crc = 0xFFFFu; unsigned i, bit;
    for (i = 0; i < n; ++i) {
        crc ^= (uint16_t)((uint16_t)(uint8_t)s[i] << 8);
        for (bit = 0; bit < 8; ++bit)
            crc = (uint16_t)((crc << 1) ^ ((crc & 0x8000u) ? 0x1021u : 0u));
    }
    return crc;
}
static int begin(const char *type)
{
    if (tx_seq == 0xFFFFFFFFu) return 0; /* Reconnect before directional seq exhaustion. */
    copy(tx, "@LOG,1"); field(session); field(++tx_seq); append(","); append(type);
    return 1;
}
static void finish(void)
{
    static const char hex[] = "0123456789ABCDEF";
    uint16_t crc = log_v1_crc(tx + 1, length(tx) - 1u);
    char tail[8]; unsigned i;
    tail[0] = '*';
    for (i = 0; i < 4; ++i) tail[i + 1] = hex[(crc >> (12u - i * 4u)) & 15u];
    tail[5] = '\r'; tail[6] = '\n'; tail[7] = 0;
    append(tail); log_v1_write(tx);
}
static void error(uint32_t ref, const char *code, const char *detail)
{
    if (!begin("ERROR")) return;
    field(ref); field(scan_id); append(","); append(code); append(","); append(detail); finish();
}
static void ack(uint32_t ref, const char *operation)
{
    if (!begin("ACK")) return;
    field(ref); append(","); append(operation); finish();
}

static void signed_field(int32_t value)
{
    append(",");
    if (value < 0) { append("-"); decimal((uint32_t)(-(int64_t)value)); }
    else decimal((uint32_t)value);
}
static const char *state_name(void)
{
    switch (state) {
        case ARMED: return "ARMED";
        case MOVING: return "MOVING"; case SETTLING: return "SETTLING";
        case MEASURING: return "MEASURING"; case WAIT_DATA_ACK: return "WAIT_DATA_ACK";
        case FINISHING: return "FINISHING"; case FAULT: return "FAULT";
        default: return "IDLE";
    }
}
static void hello(uint32_t ref, uint32_t now)
{
    if (!begin("HELLO_OK")) return;
    field(ref); append("," DEVICE_ID "," FIRMWARE); field(mask);
    append(",144,5"); field((motor_available(now) ? 1u : 0u) | 2u);
    finish();
}
static void pong(uint32_t ref, uint32_t now)
{
    if (!begin("PONG")) return;
    field(ref); append(","); append(state_name()); field(scan_id);
    signed_field(scan_id ? (int32_t)k : -1);
    signed_field(scan_id ? (int32_t)ch : -1);
    signed_field(scan_id ? (int32_t)rep : -1);
    signed_field(scan_id && rows_acked ? (int32_t)rows_acked-1 : -1);
    append(","); append(fault_reason); field(now); finish();
}
void log_v1_reset_stream(void) { rx_count = 0; }
void log_v1_init(uint8_t online_mask, int hardware_fault)
{
    unsigned i;
    button_raw = button_stable = log_buttons_pressed() & 3u;
    button_changed[0] = button_changed[1] = 0;
    mask = online_mask & ALLOWED_SENSOR_MASK; hw_fault = hardware_fault; link_fault = 0;
    session = tx_seq = control_high = last_rx = frame_started = 0;
    cache_next = rx_count = 0;
    scan_id = accepted_id = 0; terminal_sent = sensor_busy = 0;
    state = hw_fault ? FAULT : IDLE; fault_reason = hw_fault ? "INTERNAL" : "NONE";
    for (i = 0; i < CACHE_SIZE; ++i) cache[i].seq = 0;
}
static void retire_scan(void)
{
    state = equal(end_result,"FAULT") ? FAULT : IDLE;
    fault_reason = state == FAULT ? end_reason : "NONE";
    scan_id = 0; terminal_sent = 0; sensor_busy = 0;
}
static void request_finish(const char *result, const char *reason, uint32_t now)
{
    if (!scan_id || state == FINISHING) return;
    end_result = result; end_reason = reason; state = FINISHING;
    finish_at = now; terminal_sent = 0; fault_reason = equal(result,"FAULT") ? reason : "NONE";
    motor_stop(now); /* Motor STOP is transmitted before any sensor cancellation/reset. */
}
static int32_t target_angle(void) { return (int32_t)(k*360000u/points); }
static uint32_t movement_limit(uint32_t delta)
{ return 5000u+(uint32_t)((uint64_t)delta*60000u/((uint64_t)speed_mrpm*360u)); }
static void move_next(uint32_t now)
{
    state = MOVING; preparing = 0; move_started = now;
    move_limit = movement_limit(360000u/points+1u);
    if (!motor_move(target_angle(),speed_mrpm,now)) request_finish("FAULT","MOTOR_FAULT",now);
}
static void send_end(uint32_t now)
{
    if (!begin("END")) return;
    end_seq = tx_seq; field(scan_id); append(","); append(end_result);
    field(rows_acked); field(expected_rows); field(acquisition_started ? now-acquired_at : 0);
    append(","); append(end_reason); signed_field(last_k); finish();
    copy(end_wire,tx); terminal_sent = 1; end_retries = 0; retry_at = now;
}
static void send_data(LogSample *sample, uint32_t now)
{
    int32_t angle = motor_actual_mdeg();
    if (angle < -10000 || angle > 370000) { request_finish("FAULT","MOTOR_FAULT",now); return; }
    if (sample->quality == 0 && !motor_settled(target_angle(),now)) sample->quality = 4;
    if (!begin("DATA")) { request_finish("FAULT","INTERNAL",now); return; }
    data_seq = tx_seq; data_quality = sample->quality; last_k = (int)k;
    field(scan_id); field(row); field(k); field(ch); field(rep); field(now-acquired_at);
    field((uint32_t)target_angle()); signed_field(angle); signed_field(sample->distance_mm);
    field(sample->quality); field(sample->sensor_status); finish();
    copy(data_wire,tx); state = WAIT_DATA_ACK; data_retries = 0; retry_at = now;
}
static void data_acknowledged(uint32_t now)
{
    uint32_t previous_k = k;
    ++rows_acked;
    if (data_quality == 2 || data_quality == 3) ++sensor_failures[ch];
    else sensor_failures[ch] = 0;
    if (LOG_REAL_TRIAL_PARTIAL && sensor_failures[ch] >= 5) mask &= (uint8_t)~(1u << ch);
    if (!LOG_REAL_TRIAL_PARTIAL && (REQUIRED_SENSOR_MASK & (1u << ch)) && sensor_failures[ch] >= 5) {
        mask &= (uint8_t)~(1u << ch); request_finish("FAULT","SENSOR_OFFLINE",now); return;
    }
    ++row;
    if (row == expected_rows) {
        if (!closure) { k = points; ch = rep = 0; move_next(now); }
        else if (motor_settled(360000,now)) request_finish("COMPLETE","NONE",now);
        else request_finish("FAULT","MOTOR_FAULT",now);
        return;
    }
    k = row/(8u*repeats); ch = row/repeats%8u; rep = row%repeats;
    if (k != previous_k) move_next(now);
    else state = MEASURING;
}
static void buttons_tick(uint32_t now)
{
    uint8_t raw = log_buttons_pressed() & 3u, pressed = 0;
    unsigned i;
    for (i = 0; i < 2; ++i) {
        uint8_t bit = (uint8_t)(1u << i);
        if ((raw ^ button_raw) & bit) {
            button_raw ^= bit; button_changed[i] = now;
        }
        if (((button_stable ^ raw) & bit) && (uint32_t)(now-button_changed[i]) >= 20u) {
            button_stable ^= bit;
            if (raw & bit) pressed |= bit;
        }
    }
    /* STOP has priority, including simultaneous presses and held STOP at START. */
    if (button_stable & 2u) {
        if (scan_id) request_finish("STOPPED","LOCAL_STOP",now);
        else if (pressed & 2u) motor_stop(now);
        return;
    }
    /* A held start key cannot repeat or launch a scan without PC metadata. */
    if ((pressed & 1u) && !(raw & 2u) && state == ARMED && scan_id) {
        if (!motor_available(now)) request_finish("FAULT","MOTOR_TIMEOUT",now);
        else if (!motor_prepare(now)) request_finish("FAULT","MOTOR_FAULT",now);
        else { state = MOVING; preparing = 1; move_started = now; move_limit = 3000; }
    }
}
void log_v1_tick(uint32_t now)
{
    motor_tick(now);
    buttons_tick(now);
    mask &= log_sensor_online_mask();
    if (rx_count && (uint32_t)(now-frame_started) >= 1000u) rx_count = 0;
    if (session && (uint32_t)(now-last_rx) >= 5000u) {
        link_fault = 1;
        if (scan_id) request_finish("FAULT","LINK_LOSS",now);
        else { state = FAULT; fault_reason = "LINK_LOSS"; }
    }
    if (!scan_id) return;
    if (tx_seq >= 0xFFFFFF00u && state != FINISHING) request_finish("FAULT","INTERNAL",now);
    if (motor_fault() && state != FINISHING)
        request_finish("FAULT",motor_fault() == 1 ? "MOTOR_TIMEOUT" : "MOTOR_FAULT",now);
    if (state == MOVING) {
        if ((uint32_t)(now-move_started) > move_limit) request_finish("FAULT","MOTOR_TIMEOUT",now);
        else if (preparing && motor_prepared(now)) move_next(now);
        else if (!preparing && motor_settled(target_angle(),now)) { state = SETTLING; settling_at = now; }
    } else if (state == SETTLING) {
        if (!motor_settled(target_angle(),now)) {
            state = MOVING; /* Retain the original movement deadline across settling jitter. */
        } else if ((uint32_t)(now-settling_at) >= settle_ms) {
            if (k == points && !closure) request_finish("COMPLETE","NONE",now);
            else state = MEASURING;
        }
    } else if (state == MEASURING) {
        LogSample sample; int status;
        if (!sensor_busy) {
            if (!acquisition_started) { acquired_at = now; acquisition_started = 1; }
            if (!(ALLOWED_SENSOR_MASK & (1u << ch)) || (LOG_REAL_TRIAL_PARTIAL && !(mask & (1u << ch)))) {
                sample.distance_mm = -1; sample.quality = 3; sample.sensor_status = 65535;
                send_data(&sample,now); return;
            }
            status = log_sensor_begin((uint8_t)ch,timing_ms,now);
            if (status < 0) { request_finish("FAULT","INTERNAL",now); hw_fault = 1; return; }
            if (!status) {
                sample.distance_mm = -1; sample.quality = 3; sample.sensor_status = 65535;
                send_data(&sample,now); return;
            }
            sensor_busy = 1;
        }
        status = log_sensor_poll(now,&sample);
        if (status < 0) { request_finish("FAULT","INTERNAL",now); return; }
        if (status) { sensor_busy = 0; send_data(&sample,now); }
    } else if (state == WAIT_DATA_ACK && (uint32_t)(now-retry_at) >= 500u) {
        if (data_retries < 3) { ++data_retries; retry_at = now; log_v1_write(data_wire); }
        else request_finish("FAULT","LINK_LOSS",now);
    } else if (state == FINISHING) {
        if (!terminal_sent) {
            if (sensor_busy) {
                LogSample discarded; int status = log_sensor_poll(now,&discarded);
                if (status) {
                    sensor_busy = 0;
                    if (status < 0) {
                        hw_fault = 1; end_result = "FAULT"; end_reason = "INTERNAL"; fault_reason = end_reason;
                        log_sensor_cancel();
                    }
                }
            }
            if (motor_stopped(now) && !sensor_busy) send_end(now);
            else if ((uint32_t)(now-finish_at) >= 2000u) {
                if (sensor_busy) { log_sensor_cancel(); sensor_busy = 0; hw_fault = 1; }
                end_result = "FAULT"; end_reason = hw_fault ? "INTERNAL" : "MOTOR_TIMEOUT";
                fault_reason = end_reason; send_end(now);
            }
        } else if ((uint32_t)(now-retry_at) >= 1000u) {
            if (end_retries < 3) { ++end_retries; retry_at = now; log_v1_write(end_wire); }
            else retire_scan();
        }
    }
}
static int start_valid(char **p, unsigned count)
{
    uint32_t a[7]; unsigned i;
    if (count != 13) return 0;
    for (i = 0; i < 7; ++i) if (!uint_arg(p[5+i], &a[i])) return 0;
    return a[0] && (a[1] == 36 || a[1] == 72 || a[1] == 144) &&
        (a[2] == 1 || a[2] == 2 || a[2] == 3 || a[2] == 5) &&
        (a[3] == 33 || a[3] == 66 || a[3] == 100 || a[3] == 200) &&
        a[4] <= 2000 && a[5] >= 1000 && a[5] <= 30000 && a[6] <= 1 &&
        (equal(p[12], "NOW") || equal(p[12], "BUTTON"));
}
static void process(uint32_t now)
{
    char body[FRAME_MAX + 1], *p[16];
    unsigned n = rx_count, star, i, count = 1;
    uint32_t incoming_session, seq, value, ignored;
    uint16_t expected = 0;
    int is_hello, is_ping, is_start, is_stop, is_clear, is_dack, is_eack, valid;
    /* Normalize LF/CRLF for content identity; CRC is over the unchanged body. */
    if (n && rx[n-1] == '\n') --n;
    if (n && rx[n-1] == '\r') --n;
    if (n < 12 || rx[0] != '@' || rx[n-5] != '*') return;
    star = n - 5;
    for (i = star + 1; i < n; ++i) {
        char c = rx[i]; unsigned d;
        if (c >= '0' && c <= '9') d = (unsigned)(c-'0');
        else if (c >= 'A' && c <= 'F') d = (unsigned)(c-'A'+10);
        else return;
        expected = (uint16_t)((expected << 4) | d);
    }
    if (expected != log_v1_crc(rx + 1, star - 1)) return;
    for (i = 1; i < star; ++i) {
        char c = rx[i];
        if (!((c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') ||
              (c >= 'a' && c <= 'z') || c == ',' || c == '_' || c == '.' || c == '+' || c == '-')) return;
    }
    rx[n] = 0;
    for (i = 1; i < star; ++i) body[i-1] = rx[i];
    body[star-1] = 0; p[0] = body;
    for (i = 0; i < star-1; ++i) if (body[i] == ',') {
        if (count >= 16) return;
        body[i] = 0; p[count++] = body + i + 1;
    }
    if (count < 5 || !equal(p[0], "LOG") || !equal(p[1], "1") ||
        !uint_arg(p[2], &incoming_session) || !incoming_session ||
        !uint_arg(p[3], &seq) || !seq) return;
    for (i = 0; i < count; ++i) if (!p[i][0]) return;
    is_hello = equal(p[4], "HELLO"); is_ping = equal(p[4], "PING");
    is_start = equal(p[4], "START"); is_stop = equal(p[4], "STOP");
    is_clear = equal(p[4], "CLEAR_FAULT"); is_dack = equal(p[4], "DACK");
    is_eack = equal(p[4], "EACK");
    if (!is_hello && (!session || incoming_session != session)) return;
    valid = ((is_hello || is_ping || is_clear) && count == 5) ||
        (is_start && start_valid(p, count)) ||
        (is_stop && count == 6 && uint_arg(p[5], &value)) ||
        (is_dack && count == 8 && uint_arg(p[5], &ignored) && ignored &&
         uint_arg(p[6], &ignored) && uint_arg(p[7], &ignored) && ignored) ||
        (is_eack && count == 7 && uint_arg(p[5], &ignored) && ignored && uint_arg(p[6], &ignored) && ignored);

    if (is_hello && incoming_session != session) {
        if (!valid) return;
        if (scan_id || (state != IDLE && state != FAULT)) {
            uint32_t saved = session;
            session = incoming_session; error(seq,"BUSY","ACTIVE_SCAN"); session = saved; return;
        }
        log_v1_init(mask,hw_fault); session = incoming_session;
    }
    if (is_dack || is_eack) {
        if (!valid) return;
        last_rx = now;
        if (is_dack && state == WAIT_DATA_ACK) {
            uint32_t id, index, reference;
            uint_arg(p[5],&id); uint_arg(p[6],&index); uint_arg(p[7],&reference);
            if (id == scan_id && index == row && reference == data_seq) data_acknowledged(now);
        } else if (is_eack && state == FINISHING && terminal_sent) {
            uint32_t id, reference;
            uint_arg(p[5],&id); uint_arg(p[6],&reference);
            if (id == scan_id && reference == end_seq) retire_scan();
        }
        return;
    }
    if (is_ping) {
        if (valid) { last_rx = now; pong(seq,now); }
        else error(seq,"BAD_ARG","PING_FIELDS");
        return;
    }
    for (i = 0; i < CACHE_SIZE; ++i) if (cache[i].seq == seq) {
        if (equal(cache[i].request,rx)) {
            if (valid) last_rx = now;
            log_v1_write(cache[i].reply);
        } else error(seq,"SEQ_CONFLICT","CONTROL_CHANGED");
        return;
    }
    if (seq <= control_high) { error(seq,"STALE_SEQ","CONTROL_EVICTED"); return; }
    if (tx_seq == 0xFFFFFFFFu) return;
    if (valid) last_rx = now;
    control_high = seq;
    if (!valid) error(seq,"BAD_ARG","COMMAND_FIELDS");
    else if (is_hello) hello(seq,now);
    else if (is_stop) {
        if (value && value != scan_id) error(seq,"SCAN_MISMATCH","NO_MATCHING_SCAN");
        else {
            ack(seq,"STOP");
            if (scan_id) request_finish("STOPPED","USER_STOP",now);
            else motor_stop(now);
        }
    } else if (is_clear) {
        if (scan_id) error(seq,"BUSY","SCAN_NOT_TERMINATED");
        else if (hw_fault) error(seq,"INTERNAL","HARDWARE_FAULT");
        else if (!motor_clear_fault(now)) error(seq,"MOTOR_FAULT","STOP_FEEDBACK_REQUIRED");
        else { state = IDLE; link_fault = 0; fault_reason = "NONE"; ack(seq,"CLEAR_FAULT"); }
    } else if (is_start) {
        uint32_t a[7];
        for (i = 0; i < 7; ++i) uint_arg(p[5+i],&a[i]);
        if (state != IDLE || scan_id) error(seq,"BUSY","DEVICE_NOT_IDLE");
        else if ((mask & REQUIRED_SENSOR_MASK) != REQUIRED_SENSOR_MASK) error(seq,"SENSOR_OFFLINE","REQUIRED_CHANNEL_OFFLINE");
        else if ((button_raw | button_stable) & 2u) error(seq,"BUSY","LOCAL_STOP_HELD");
        else if (a[0] <= accepted_id) error(seq,"BUSY","SCAN_ID_USED");
        else if ((uint64_t)tx_seq+(a[1]+a[6])*8u*a[2]*4u+10000u >= 0xFFFFFF00u)
            error(seq,"UNSUPPORTED","SEQ_EXHAUSTED");
        else if (!motor_available(now)) error(seq,"MOTOR_TIMEOUT","FEEDBACK_REQUIRED");
        else if (!motor_speed_supported(a[5])) error(seq,"UNSUPPORTED","SPEED_RESOLUTION");
        else if (equal(p[12],"NOW") && !motor_prepare(now)) error(seq,"BUSY","MOTOR_NOT_STATIONARY");
        else {
            scan_id = accepted_id = a[0]; points = a[1]; repeats = a[2]; timing_ms = a[3];
            settle_ms = a[4]; speed_mrpm = a[5]; closure = a[6];
            expected_rows = (points+closure)*8u*repeats; row = rows_acked = k = ch = rep = 0;
            for (i = 0; i < 8; ++i) sensor_failures[i] = 0;
            last_k = -1; acquisition_started = sensor_busy = terminal_sent = 0;
            state = equal(p[12],"BUTTON") ? ARMED : MOVING;
            preparing = 1; move_started = now; move_limit = 3000;
            fault_reason = "NONE"; ack(seq,"START");
        }
    } else error(seq,"UNSUPPORTED","UNKNOWN_CONTROL");
    cache[cache_next].seq = seq;
    copy(cache[cache_next].request,rx); copy(cache[cache_next].reply,tx);
    cache_next = (cache_next+1u)%CACHE_SIZE;
}
void log_v1_feed(uint8_t byte, uint32_t now)
{
    log_v1_tick(now);
    if (byte == '@') { rx_count = 0; frame_started = now; }
    else if (!rx_count) return;
    if (rx_count >= FRAME_MAX) { rx_count = 0; return; }
    rx[rx_count++] = (char)byte;
    if (byte == '\n') { rx[rx_count] = 0; process(now); rx_count = 0; }
}
