#ifndef MOTOR_EMM_H
#define MOTOR_EMM_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
void motor_init(void);
void motor_feed(uint8_t byte, uint32_t now);
void motor_rx_error(void);
void motor_tick(uint32_t now);
int motor_available(uint32_t now);
int motor_speed_supported(uint32_t speed_mrpm);
int motor_prepare(uint32_t now);
int motor_prepared(uint32_t now);
int motor_move(int32_t target_mdeg, uint32_t speed_mrpm, uint32_t now);
int motor_settled(int32_t target_mdeg, uint32_t now);
void motor_stop(uint32_t now);
int motor_stopped(uint32_t now);
int motor_fault(void); /* 1=communication timeout; 2=response/drive fault. */
int motor_clear_fault(uint32_t now);
int32_t motor_actual_mdeg(void);
int motor_write_bytes(const uint8_t *bytes, unsigned count);
#ifdef __cplusplus
}
#endif
#endif
