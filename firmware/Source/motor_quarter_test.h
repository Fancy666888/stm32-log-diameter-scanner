#ifndef MOTOR_QUARTER_TEST_H
#define MOTOR_QUARTER_TEST_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
void motor_quarter_test_init(uint32_t now);
void motor_quarter_test_step(uint32_t now);
void motor_test_report(const char *message);
#ifdef __cplusplus
}
#endif
#endif
