#ifndef LOG_V1_H
#define LOG_V1_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* LOG V1 acquisition peer with Emm actual-angle feedback; no boot-time motion. */
void log_v1_init(uint8_t online_mask, int hardware_fault);
void log_v1_feed(uint8_t byte, uint32_t now_ms);
void log_v1_tick(uint32_t now_ms);
void log_v1_reset_stream(void);
uint16_t log_v1_crc(const char *data, unsigned count);
/* Platform supplies raw transmission; never route plain debug prints here. */
void log_v1_write(const char *wire);
uint8_t log_buttons_pressed(void); /* Platform: active pressed mask, PA0=start, PA1=stop. */
typedef struct {
    int32_t distance_mm;
    uint16_t sensor_status;
    uint8_t quality;
} LogSample;
int log_sensor_begin(uint8_t ch, uint32_t timing_ms, uint32_t now);
int log_sensor_poll(uint32_t now, LogSample *sample); /* 0=pending, 1=done, -1=unsafe hardware. */
void log_sensor_cancel(void);
uint8_t log_sensor_online_mask(void);
#ifdef __cplusplus
}
#endif
#endif
