#include "bsp.h"
#include "Wire.h"
#include "VL53L0X.h"
#include "test_config.h"
#include "log_v1.h"
#include "motor_emm.h"
#ifndef MOTOR_QUARTER_TEST
#define MOTOR_QUARTER_TEST 0
#endif
#if MOTOR_QUARTER_TEST
#include "motor_quarter_test.h"
#endif
/* The Keil project may include the test source in either target. */
extern "C" void motor_test_report(const char *message) { uart_text(message); }

extern "C" uint8_t log_buttons_pressed(void) { return board_buttons_pressed(); }
extern "C" void log_v1_write(const char *wire) { uart_write_raw(wire); }
extern "C" int motor_write_bytes(const uint8_t *data, unsigned count) { return motor_uart_write(data,count); }
static void protocol_poll(void)
{
    int byte;
    while ((byte = motor_uart_rx_byte()) != -1) {
        if (byte == -2) motor_rx_error();
        else motor_feed((uint8_t)byte,millis());
    }
    while ((byte = uart_rx_byte()) != -1) {
        if (byte == -2) log_v1_reset_stream();
        else log_v1_feed((uint8_t)byte, millis());
    }
    log_v1_tick(millis());
}

/* All addresses are 7-bit. Each device keeps 0x29 on its own branch. */
static const uint8_t MUX = 0x70, SENSOR = 0x29;
static const char *const sites[8] = {"U2", "U4", "U8", "U6", "U10", "U12", "U14", "U16"};
enum State { DISABLED, EMPTY, WRONG_ID, INIT_FAILED, READY, IO_ERROR, RANGE_TIMEOUT, CHANNEL_FAULT };
static const char *const names[] = {"DISABLED", "EMPTY / NO_ACK", "WRONG_ID", "INIT_FAILED", "READY",
    "I2C_ERROR / DISABLED", "RANGE_TIMEOUT / DISABLED", "CHANNEL_FAULT / DISABLED"};
static VL53L0X sensors[8]; // Independent stop_variable/calibration state for each sensor.
static State states[8];
static uint32_t valid[8], invalid[8];
static int current_channel = -1;

static void label(uint8_t ch)
{
    uart_text("CH"); uart_uint(ch); uart_text(" ("); uart_text(sites[ch]); uart_text(") ");
}
static void park(const char *reason)
{
    uart_text("\r\nFATAL: "); uart_text(reason); uart_text("\r\n");
    if (current_channel >= 0) {
        uart_text("LAST_CHANNEL="); label((uint8_t)current_channel); uart_text("\r\n");
    }
    // Release both open-drain outputs. No bus transactions after this point.
    (*(volatile uint32_t *)0x40010C10u) = (1u << 6) | (1u << 7);
#if LOG_V1_MODE
    log_v1_init(0, 1);
    for (;;) protocol_poll(); /* Fault stays queryable, with no further I2C activity. */
#endif
    uart_text("PARKED: no further I2C. Channel state may be UNKNOWN.\r\n");
    uart_text("Measure 5V / channel 3.3V / SCL / SDA. Full power-cycle before retry.\r\n");
    for (;;) {
        uart_text("GPIO levels="); uart_uint(i2c_lines());
        uart_text(" (3=both read HIGH; NOT a voltage measurement)\r\n"); delay(3000);
    }
}
static bool mux_checked(uint8_t mask)
{
    uint8_t actual = 0xFF;
    // OFF or exactly one branch; never connect multiple devices at address 0x29.
    if (mask && (mask & (mask - 1u))) return false;
    return i2c_write(MUX, &mask, 1) && i2c_read(MUX, &actual, 1) && actual == mask;
}
static void all_off(void)
{
    if (!mux_checked(0)) {
        uart_text("WARN: MUX_OFF failed; one recovery attempt.\r\n");
        if (!i2c_recover() || !mux_checked(0)) park("CANNOT_DISABLE_MUX");
    }
}
static bool select_channel(uint8_t ch)
{
    current_channel = ch;
    if (mux_checked((uint8_t)(1u << ch))) return true;
    label(ch); uart_text("CHANNEL_SELECT_OR_READBACK_FAILED\r\n");
    states[ch] = CHANNEL_FAULT;
    all_off(); // Continue ONLY if disconnection can be confirmed.
    return false;
}
static bool reset_selected(VL53L0X &sensor)
{
    Wire.clearErrors();
    // An interrupted init might have left the private register page selected.
    sensor.writeReg(0xFF, 0x00);
    sensor.writeReg(VL53L0X::SOFT_RESET_GO2_SOFT_RESET_N, 0); delay(100);
    sensor.writeReg(VL53L0X::SOFT_RESET_GO2_SOFT_RESET_N, 1); delay(100);
    return !Wire.failed();
}
static void quarantine(uint8_t ch, State why)
{
    states[ch] = why;
    // Stop an outstanding optical measurement before starting another sensor.
    if (!i2c_recover() || !reset_selected(sensors[ch])) {
        all_off();
        park("SENSOR_RESET_FAILED: measurement stop could not be confirmed");
    }
    all_off();
}
static void initialize_channel(uint8_t ch)
{
    if (!(ENABLED_CHANNEL_MASK & (1u << ch))) {
        states[ch] = DISABLED; label(ch); uart_text("DISABLED by test_config.h\r\n"); return;
    }
    label(ch); uart_text("SELECT / PROBE\r\n");
    if (!select_channel(ch)) return;
    if (!i2c_write(SENSOR, 0, 0)) {
        states[ch] = EMPTY; all_off();
        label(ch); uart_text("EMPTY / NO_ACK (check assembly if sensor is fitted)\r\n"); return;
    }
    VL53L0X &sensor = sensors[ch];
    sensor.setTimeout(SENSOR_TIMEOUT_MS);
    Wire.clearErrors();
    uint8_t id = sensor.readReg(0xC0);
    if (Wire.failed()) {
        label(ch); uart_text("ID_READ_ERROR\r\n"); quarantine(ch, IO_ERROR); return;
    }
    label(ch); uart_text("MODEL_ID=0x"); uart_hex(id); uart_text("\r\n");
    if (id != 0xEE) { states[ch] = WRONG_ID; all_off(); return; }
    bool ok = reset_selected(sensor);
    if (ok) ok = sensor.init(true);
    if (ok && !Wire.failed()) ok = sensor.setMeasurementTimingBudget(TIMING_BUDGET_US);
    if (!ok || Wire.failed()) {
        label(ch); uart_text("INIT_FAILED\r\n"); quarantine(ch, INIT_FAILED); return;
    }
    states[ch] = READY; all_off(); label(ch); uart_text("INIT_OK\r\n");
}
enum SampleResult { SAMPLE_OK, SAMPLE_TIMEOUT, SAMPLE_IO_ERROR };
static SampleResult read_single(VL53L0X &sensor, uint16_t &mm, uint8_t &hw)
{
    Wire.clearErrors();
    sensor.writeReg(VL53L0X::SYSTEM_INTERRUPT_CLEAR, 1);
    sensor.startSingle();
    if (Wire.failed()) return SAMPLE_IO_ERROR;
    uint32_t start = millis();
    for (;;) {
        uint8_t busy = sensor.readReg(VL53L0X::SYSRANGE_START);
        if (Wire.failed()) return SAMPLE_IO_ERROR;
        if (!(busy & 1u)) break;
        if ((uint32_t)(millis() - start) >= SENSOR_TIMEOUT_MS) return SAMPLE_TIMEOUT;
        delay(1);
    }
    start = millis();
    for (;;) {
        uint8_t irq = sensor.readReg(VL53L0X::RESULT_INTERRUPT_STATUS);
        if (Wire.failed()) return SAMPLE_IO_ERROR;
        if (irq & 7u) break;
        if ((uint32_t)(millis() - start) >= SENSOR_TIMEOUT_MS) return SAMPLE_TIMEOUT;
        delay(1);
    }
    // Same snapshot: capture status and range BEFORE clearing the interrupt.
    uint8_t result[12];
    sensor.readMulti(VL53L0X::RESULT_RANGE_STATUS, result, sizeof(result));
    if (Wire.failed()) return SAMPLE_IO_ERROR;
    hw = (result[0] & 0x78u) >> 3;
    mm = (uint16_t)(((uint16_t)result[10] << 8) | result[11]);
    sensor.writeReg(VL53L0X::SYSTEM_INTERRUPT_CLEAR, 1);
    return Wire.failed() ? SAMPLE_IO_ERROR : SAMPLE_OK;
}
static void sample_channel(uint8_t ch)
{
    if (states[ch] != READY) {
        label(ch); uart_text(names[states[ch]]); uart_text("\r\n"); return;
    }
    if (!select_channel(ch)) return;
    uint16_t mm = 0; uint8_t hw = 0;
    SampleResult result = read_single(sensors[ch], mm, hw);
    if (result != SAMPLE_OK) {
        label(ch); uart_text(result == SAMPLE_TIMEOUT ? "RANGE_TIMEOUT\r\n" : "I2C_ERROR\r\n");
        quarantine(ch, result == SAMPLE_TIMEOUT ? RANGE_TIMEOUT : IO_ERROR); return;
    }
    all_off(); label(ch);
    if (hw == 11 && mm < 8190u) {
        ++valid[ch]; uart_text("distance="); uart_uint(mm); uart_text(" mm  HW_OK");
    } else {
        ++invalid[ch]; uart_text("INVALID raw_mm="); uart_uint(mm);
    }
    uart_text(" hw_status="); uart_uint(hw); uart_text("\r\n");
}
/* LOG measurements are cooperative: STOP/PING and motor feedback run between I2C polls. */
static int sensor_phase, sensor_active = -1, sensor_unsafe;
static uint32_t sensor_started, sensor_action, configured_budget[8];
static uint8_t failed_quality;
uint8_t log_sensor_online_mask(void)
{
    uint8_t online = 0;
    if (sensor_unsafe) return 0;
    for (uint8_t i = 0; i < 8; ++i) if (states[i] == READY) online |= (uint8_t)(1u << i);
    return online;
}
int log_sensor_begin(uint8_t ch, uint32_t timing_ms, uint32_t now)
{
    if (sensor_unsafe) return -1;
    if (sensor_phase || ch >= 8 || states[ch] != READY) return 0;
    sensor_active = ch;
    if (!mux_checked((uint8_t)(1u << ch))) {
        states[ch] = CHANNEL_FAULT;
        if (!mux_checked(0)) { sensor_unsafe = 1; return -1; }
        sensor_active = -1; return 0;
    }
    Wire.clearErrors();
    if (configured_budget[ch] != timing_ms) {
        if (!sensors[ch].setMeasurementTimingBudget(timing_ms*1000u) || Wire.failed()) {
            states[ch] = INIT_FAILED;
            if (!mux_checked(0)) { sensor_unsafe = 1; return -1; }
            sensor_active = -1; return 0;
        }
        configured_budget[ch] = timing_ms;
    }
    sensors[ch].writeReg(VL53L0X::SYSTEM_INTERRUPT_CLEAR,1);
    sensors[ch].startSingle();
    sensor_started = now; sensor_phase = 1;
    return 1;
}
int log_sensor_poll(uint32_t now, LogSample *sample)
{
    if (sensor_unsafe || sensor_active < 0) return -1;
    VL53L0X &sensor = sensors[sensor_active];
    if (sensor_phase == 3 || sensor_phase == 4) {
        if ((uint32_t)(now-sensor_action) < 100u) return 0;
        if (sensor_phase == 3) {
            Wire.clearErrors(); sensor.writeReg(VL53L0X::SOFT_RESET_GO2_SOFT_RESET_N,1);
            if (Wire.failed()) { sensor_unsafe = 1; return -1; }
            sensor_phase = 4; sensor_action = now; return 0;
        }
        if (!mux_checked(0)) { sensor_unsafe = 1; return -1; }
        states[sensor_active] = failed_quality == 2 ? RANGE_TIMEOUT : IO_ERROR;
        sample->quality = failed_quality; sample->distance_mm = -1; sample->sensor_status = 65535;
        sensor_phase = 0; sensor_active = -1; return 1;
    }
    uint8_t value = sensor.readReg(sensor_phase == 1 ? VL53L0X::SYSRANGE_START : VL53L0X::RESULT_INTERRUPT_STATUS);
    if (Wire.failed() || (uint32_t)(now-sensor_started) >= SENSOR_TIMEOUT_MS) {
        failed_quality = Wire.failed() ? 3 : 2;
        Wire.clearErrors(); sensor.writeReg(0xFF,0); sensor.writeReg(VL53L0X::SOFT_RESET_GO2_SOFT_RESET_N,0);
        if (Wire.failed()) { sensor_unsafe = 1; return -1; }
        sensor_action = now; sensor_phase = 3; return 0;
    }
    if (sensor_phase == 1) { if (!(value & 1u)) sensor_phase = 2; return 0; }
    if (!(value & 7u)) return 0;
    uint8_t result[12] = {0}; sensor.readMulti(VL53L0X::RESULT_RANGE_STATUS,result,sizeof(result));
    uint8_t hw = (result[0] & 0x78u) >> 3;
    uint16_t mm = (uint16_t)(((uint16_t)result[10] << 8) | result[11]);
    sensor.writeReg(VL53L0X::SYSTEM_INTERRUPT_CLEAR,1);
    if (Wire.failed()) {
        failed_quality = 3; Wire.clearErrors(); sensor.writeReg(0xFF,0);
        sensor.writeReg(VL53L0X::SOFT_RESET_GO2_SOFT_RESET_N,0);
        if (Wire.failed()) { sensor_unsafe = 1; return -1; }
        sensor_action = now; sensor_phase = 3; return 0;
    }
    if (!mux_checked(0)) { sensor_unsafe = 1; return -1; }
    sample->distance_mm = (mm >= 1 && mm <= 2000) ? (int32_t)mm : -1;
    sample->quality = (hw == 11 && sample->distance_mm > 0) ? 0 : 1;
    /* Pololu exposes HW register status, not the ST API RangeStatus; do not mislabel it. */
    sample->sensor_status = 65535;
    sensor_phase = 0; sensor_active = -1; return 1;
}
void log_sensor_cancel(void)
{
    if (sensor_active >= 0 && !sensor_unsafe) {
        Wire.clearErrors(); sensors[sensor_active].writeReg(0xFF,0);
        sensors[sensor_active].writeReg(VL53L0X::SOFT_RESET_GO2_SOFT_RESET_N,0);
        if (Wire.failed() || !mux_checked(0)) sensor_unsafe = 1;
        states[sensor_active] = INIT_FAILED;
    }
    sensor_phase = 0; sensor_active = -1;
}
int main(void)
{
#if MOTOR_QUARTER_TEST
    uart_set_logging(1);
    board_init();
    motor_init();
    motor_quarter_test_init(millis());
    for (;;) {
        int byte;
        while ((byte = motor_uart_rx_byte()) != -1) {
            if (byte == -2) motor_rx_error();
            else motor_feed((uint8_t)byte, millis());
        }
        motor_tick(millis());
        motor_quarter_test_step(millis());
    }
#endif
    uart_set_logging(!LOG_V1_MODE);
    board_init(); delay(300);
    uart_text("\r\nSTM32F103C8T6 / VL53L0X 8CH TEST v2.1\r\n");
    uart_text("HSI 8MHz | USART1 9600 8N1 | PB6=SCL PB7=SDA\r\n");
    uart_text("F103 custom board | sensor header: 1=GND 2=5V 3=SCL 4=SDA\r\n");
    uart_text("Debug: PA9=TX PA10=RX | LED2=PB8 active HIGH\r\n");
    uart_text("Sequential SINGLE SHOT | enabled_mask=0x"); uart_hex(ENABLED_CHANNEL_MASK);
    uart_text(" | timing_budget_us="); uart_uint(TIMING_BUDGET_US); uart_text("\r\n");
    uart_text("Full board power-cycle required after flashing or soldering.\r\n");
    if (!i2c_recover()) park("BASELINE_BUS_STUCK");
    if (!mux_checked(0)) park("MUX_NOT_FOUND_OR_CONTROL_ERROR");
    uart_text("MUX_OK 0x70 / all channels OFF\r\n");
    for (uint8_t ch = 0; ch < 8; ++ch) initialize_channel(ch);
    current_channel = -1;
    uint8_t ready = 0;
    for (uint8_t ch = 0; ch < 8; ++ch) if (states[ch] == READY) ++ready;
    uart_text("INIT_DONE ready="); uart_uint(ready); uart_text("/8 (initialization, NOT ranging pass)\r\n");
    uart_text("Place a white target 100-500 mm from the sensor under test.\r\n");
    uart_text("Missing/disabled channels are not retried; power-cycle after repair.\r\n");
#if LOG_V1_MODE
    uint8_t online_mask = 0;
    for (uint8_t ch = 0; ch < 8; ++ch) if (states[ch] == READY) online_mask |= (uint8_t)(1u << ch);
    motor_init();
    log_v1_init(online_mask, 0);
    for (;;) protocol_poll();
#else
    uint32_t round = 0;
    for (;;) {
        uint32_t start = millis();
        uart_text("\r\n=== ROUND "); uart_uint(++round); uart_text(" ===\r\n");
        for (uint8_t ch = 0; ch < 8; ++ch) sample_channel(ch);
        current_channel = -1;
        uart_text("ROUND_END elapsed_ms="); uart_uint(millis() - start);
        uart_text(" / all channels OFF\r\n");
        if ((round % 10u) == 0) {
            uart_text("STATS: cumulative valid/invalid completed measurements\r\n");
            for (uint8_t ch = 0; ch < 8; ++ch) {
                label(ch); uart_text(names[states[ch]]);
                uart_text(" valid="); uart_uint(valid[ch]);
                uart_text(" invalid="); uart_uint(invalid[ch]); uart_text("\r\n");
            }
        }
        led_toggle(); delay(ROUND_PAUSE_MS);
    }
#endif
}
