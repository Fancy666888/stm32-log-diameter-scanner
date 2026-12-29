#include "motor_emm.h"
#include "test_config.h"

/* Manufacturer manual V1.0.5 pp.57,60,71-74,77. Fixed 0x6B, big endian fields. */
static uint8_t rx[16], command[16], pending, command_size, retry, flags, options;
static unsigned rx_count, query_index;
static uint32_t sent_at, query_at, stamp[4], operation_at, rx_at;
static uint8_t seen, stable, operation, acknowledged, prepare_phase, origin_marked;
static int failure;
static int64_t position, previous_position;
static uint16_t velocity;
static int32_t target;

static int64_t absolute(int64_t x) { return x < 0 ? -x : x; }
void motor_init(void)
{
    unsigned i;
    rx_count = query_index = 0; pending = command_size = retry = flags = options = 0;
    seen = stable = operation = acknowledged = prepare_phase = origin_marked = 0; failure = 0;
    sent_at = query_at = operation_at = rx_at = 0; position = previous_position = 0; velocity = 0;
    for (i = 0; i < 4; ++i) stamp[i] = 0;
}
static void issue(const uint8_t *data, unsigned n, uint32_t now)
{
    unsigned i;
    for (i = 0; i < n; ++i) command[i] = data[i];
    pending = data[1]; command_size = (uint8_t)n; retry = 0; sent_at = now;
    if (!motor_write_bytes(command, n)) failure = 1;
}
void motor_rx_error(void) { rx_count = 0; }
static void accept_frame(unsigned n, uint32_t now)
{
    unsigned slot; uint32_t magnitude;
    uint8_t code = rx[1];
    if (rx[0] != MOTOR_ADDRESS || rx[n-1] != 0x6Bu || code != pending) return;
    if (n == 4 && (rx[2] == 0xE2u || rx[2] == 0xEEu)) {
        pending = 0; failure = 2; return;
    }
    if (code == 0x1Au || code == 0x3Au || code == 0x35u || code == 0x36u) {
        if (code == 0x1Au) { options = rx[3]; slot = 0; } /* 16-bit flags, big endian; low byte has mode bits. */
        else if (code == 0x3Au) {
            flags = rx[2]; slot = 1;
            if (flags & 0x0Cu) failure = 2; /* Cgi/Cgp: never auto-clear a stall. */
            if (origin_marked && !(flags & 0x80u)) failure = 2; /* Driver reboot invalidates scan zero. */
        } else if (code == 0x35u) {
            if (rx[2] > 1u) return;
            velocity = (uint16_t)(((uint16_t)rx[3] << 8) | rx[4]); slot = 2;
        } else {
            if (rx[2] > 1u) return;
            magnitude = ((uint32_t)rx[3] << 24) | ((uint32_t)rx[4] << 16) | ((uint32_t)rx[5] << 8) | rx[6];
            previous_position = position;
            position = (int64_t)magnitude * 360000 / 65536;
            if (rx[2]) position = -position;
            position *= MOTOR_FEEDBACK_SIGN;
            if (absolute(position-previous_position) <= 100) { if (stable < 255) ++stable; }
            else stable = 0;
            slot = 3;
        }
        seen |= (uint8_t)(1u << slot); stamp[slot] = now; pending = 0;
    } else if (n == 4 && rx[2] == 0x02u) {
        pending = 0;
        if (operation == 1 && code == 0xF3u) {
            const uint8_t stop[] = {MOTOR_ADDRESS, 0xFE, 0x98, 0, 0x6B};
            prepare_phase = 2; issue(stop, sizeof(stop), now);
        } else if (operation == 1 && code == 0xFEu && prepare_phase == 2) {
            acknowledged = 1; stable = 0; seen &= 1u;
        } else if (operation == 1 && code == 0x0Au && prepare_phase == 3) {
            const uint8_t marker[] = {MOTOR_ADDRESS, 0x50, 1, 0x6B};
            prepare_phase = 4; issue(marker,sizeof(marker),now);
        } else if ((operation == 1 && code == 0x50u) || (operation == 2 && code == 0xFDu) ||
                   (operation == 3 && code == 0xFEu)) {
            if (code == 0x50u) origin_marked = 1;
            acknowledged = 1; stable = 0; operation_at = now;
            seen &= 1u; /* Require new status, speed AND position, not pre-command feedback. */
        }
    }
}
void motor_feed(uint8_t byte, uint32_t now)
{
    unsigned n, i;
    if (!rx_count && byte != MOTOR_ADDRESS) return;
    if (rx_count && (uint32_t)(now-rx_at) > 50u) rx_count = 0;
    if (!rx_count && byte != MOTOR_ADDRESS) return;
    rx_at = now;
    rx[rx_count++] = byte;
    if (rx_count < 2) return;
    switch (rx[1]) {
        case 0x36: n = 8; break;
        case 0x35: n = 6; break;
        case 0x1A: n = 5; break; /* Observed: 01 1A 00 06 6B; status is two bytes. */
        case 0x3A: case 0xF3: case 0x0A: case 0x50: case 0xFD: case 0xFE: n = 4; break;
        default: n = 0; break;
    }
    if (rx_count == 4 && (rx[2] == 0xE2u || rx[2] == 0xEEu) && rx[3] == 0x6Bu) n = 4;
    if (n && rx_count < n) return;
    if (n && rx[n-1] == 0x6Bu) { accept_frame(n, now); rx_count = 0; }
    else {
        /* Recover one byte at a time; 0x6B inside a position is not a frame delimiter. */
        for (i = 1; i < rx_count; ++i) rx[i-1] = rx[i];
        --rx_count;
        while (rx_count && rx[0] != MOTOR_ADDRESS) {
            for (i = 1; i < rx_count; ++i) rx[i-1] = rx[i];
            --rx_count;
        }
    }
}
int motor_available(uint32_t now)
{
    unsigned i;
    if (seen != 15u || (options & 6u) != 6u || (flags & 0x0Cu)) return 0;
    /* Expected 1.8-degree type and configured microsteps; reject type mismatch. */
    if ((options & 1u) != MOTOR_TYPE_09_DEG) return 0;
    for (i = 0; i < 4; ++i) if ((uint32_t)(now-stamp[i]) > 500u) return 0;
    return 1;
}
int motor_speed_supported(uint32_t speed)
{
    unsigned resolution = (options & 0x80u) ? 100u : 1000u;
    return speed >= 1000u && speed <= 30000u && speed % resolution == 0;
}
int motor_prepare(uint32_t now)
{
    const uint8_t enable[] = {MOTOR_ADDRESS, 0xF3, 0xAB, 1, 0, 0x6B};
    if (!motor_available(now) || velocity || stable < 3 || (flags & 0x0Cu)) return 0;
    failure = 0; origin_marked = 0; operation = 1; prepare_phase = 1; acknowledged = stable = 0; operation_at = now; rx_count = 0;
    issue(enable, sizeof(enable), now); return 1;
}
static int stationary(uint32_t now)
{ return motor_available(now) && velocity == 0 && stable >= 3; }
int motor_prepared(uint32_t now)
{ return operation == 1 && prepare_phase == 4 && acknowledged && stationary(now) && (flags & 0x81u) == 0x81u && absolute(position) <= 100; }
int motor_move(int32_t angle, uint32_t speed, uint32_t now)
{
    uint32_t pulses; uint16_t rpm; uint8_t data[13]; unsigned i;
    if (angle < 0 || angle > 360000 || !motor_speed_supported(speed)) return 0;
    pulses = (uint32_t)(((uint64_t)(uint32_t)angle*MOTOR_PULSES_PER_REV+180000u)/360000u);
    rpm = (uint16_t)(speed/((options & 0x80u) ? 100u : 1000u));
    data[0] = MOTOR_ADDRESS; data[1] = 0xFD; data[2] = MOTOR_POSITIVE_DIR;
    data[3] = (uint8_t)(rpm >> 8); data[4] = (uint8_t)rpm; data[5] = MOTOR_ACCELERATION;
    for (i = 0; i < 4; ++i) data[6+i] = (uint8_t)(pulses >> (24u-i*8u));
    data[10] = 1; data[11] = 0; data[12] = 0x6B; /* absolute, immediate */
    operation = 2; target = angle; acknowledged = stable = 0; operation_at = now; rx_count = 0;
    issue(data, sizeof(data), now); return !failure;
}
int motor_settled(int32_t angle, uint32_t now)
{
    return operation == 2 && acknowledged && target == angle && stationary(now) &&
           (flags & 3u) == 3u && (uint32_t)(now-stamp[3]) <= 100u && absolute(position-angle) <= 500;
}
void motor_stop(uint32_t now)
{
    const uint8_t stop[] = {MOTOR_ADDRESS, 0xFE, 0x98, 0, 0x6B};
    operation = 3; acknowledged = stable = 0; operation_at = now; rx_count = 0;
    issue(stop, sizeof(stop), now); /* Preempts outstanding position/read transactions. */
}
int motor_stopped(uint32_t now)
{
    unsigned i;
    if (operation != 3 || !acknowledged || velocity || stable < 3) return 0;
    if (origin_marked && !(flags & 0x80u)) return 0;
    for (i = 1; i < 4; ++i) if (!(seen & (1u << i)) || (uint32_t)(now-stamp[i]) > 150u) return 0;
    return 1;
}
int motor_fault(void) { return failure; }
int motor_clear_fault(uint32_t now)
{
    if (!stationary(now) || (flags & 0x0Cu)) return 0;
    failure = 0; operation = 0; origin_marked = 0; return 1;
}
int32_t motor_actual_mdeg(void)
{
    if (position > 2147483647) return 2147483647;
    if (position < -2147483647) return -2147483647;
    return (int32_t)position;
}
void motor_tick(uint32_t now)
{
    static const uint8_t queries[] = {0x1A, 0x3A, 0x35, 0x36};
    if (rx_count && (uint32_t)(now-rx_at) > 50u) rx_count = 0;
    if (!pending && operation == 1 && prepare_phase == 2 && acknowledged && stationary(now)) {
        const uint8_t zero[] = {MOTOR_ADDRESS, 0x0A, 0x6D, 0x6B};
        prepare_phase = 3; acknowledged = 0; issue(zero,sizeof(zero),now);
    }
    if (pending) {
        if ((uint32_t)(now-sent_at) >= 100u) {
            if (retry < 3) { ++retry; sent_at = now; if (!motor_write_bytes(command, command_size)) failure = 1; }
            else { pending = 0; failure = 1; rx_count = 0; }
        }
    } else if ((uint32_t)(now-query_at) >= 10u) {
        uint8_t data[3];
        data[0] = MOTOR_ADDRESS; data[1] = queries[query_index++ % 4u]; data[2] = 0x6B;
        query_at = now; issue(data, sizeof(data), now);
    }
}
