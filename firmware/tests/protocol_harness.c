#include "log_v1.h"
#include "motor_emm.h"
/* Runs the production C source in Cortex-M3 emulation, without board MMIO. */
volatile char test_output[8192];
volatile unsigned test_output_count;
void log_v1_write(const char *wire)
{
    while (*wire && test_output_count < sizeof(test_output))
        test_output[test_output_count++] = *wire++;
}
void test_clear_output(void) { test_output_count = 0; }
volatile uint8_t test_motor_output[512];
volatile unsigned test_motor_count;
volatile unsigned test_sensor_count, test_sensor_active, test_sensor_started, test_sensor_timing;
volatile unsigned test_sensor_mask, test_quality, test_buttons;
uint8_t log_buttons_pressed(void) { return (uint8_t)test_buttons; }
volatile int test_fault_channel;
static unsigned selected;
int motor_write_bytes(const uint8_t *data, unsigned count)
{
    unsigned i;
    for (i = 0; i < count && test_motor_count < sizeof(test_motor_output); ++i)
        test_motor_output[test_motor_count++] = data[i];
    return 1;
}
void test_clear_motor_output(void) { test_motor_count = 0; }
void test_init(unsigned mask, unsigned fault)
{
    test_motor_count = test_output_count = test_sensor_count = test_sensor_active = 0;
    test_buttons = 0;
    test_sensor_mask = mask; test_fault_channel = -1; test_quality = 0;
    motor_init(); log_v1_init((uint8_t)mask,(int)fault);
}
uint8_t log_sensor_online_mask(void) { return (uint8_t)test_sensor_mask; }
int log_sensor_begin(uint8_t ch, uint32_t timing_ms, uint32_t now)
{
    selected = ch; test_sensor_active = 1; test_sensor_started = now; test_sensor_timing = timing_ms;
    return 1;
}
int log_sensor_poll(uint32_t now, LogSample *sample)
{
    if ((uint32_t)(now-test_sensor_started) < test_sensor_timing) return 0;
    sample->quality = (int)selected == test_fault_channel ? (uint8_t)test_quality : 0;
    sample->distance_mm = sample->quality ? -1 : 50;
    sample->sensor_status = 65535; test_sensor_active = 0; ++test_sensor_count; return 1;
}
void log_sensor_cancel(void) { test_sensor_active = 0; }
