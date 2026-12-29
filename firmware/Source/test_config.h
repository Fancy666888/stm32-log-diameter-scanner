#ifndef TEST_CONFIG_H
#define TEST_CONFIG_H
/* 0xFF: CH0..CH7; 0x01: CH0 only; 0x10: CH4 only. Rebuild after editing. */
#ifndef LOG_REAL_TRIAL_7CH
#define LOG_REAL_TRIAL_7CH 0
#endif
#ifndef LOG_REAL_TRIAL_PARTIAL
#define LOG_REAL_TRIAL_PARTIAL 0
#endif
#if LOG_REAL_TRIAL_7CH || LOG_REAL_TRIAL_PARTIAL
#define ENABLED_CHANNEL_MASK 0xFDu /* CH1 intentionally isolated; seven-channel trial only. */
#else
#define ENABLED_CHANNEL_MASK 0xFFu
#endif
/* 1: LOG V1 scans + Emm USART3 (PB10/PB11), 115200 8N1. 0: original 9600 paper-ranging text. */
#ifndef LOG_V1_MODE
#define LOG_V1_MODE 1
#endif
#define TIMING_BUDGET_US 50000u
#define SENSOR_TIMEOUT_MS 500u
#define ROUND_PAUSE_MS 200u
#define MOTOR_ADDRESS 1u
#define MOTOR_PULSES_PER_REV 3200u /* 1.8-degree motor, 16 microsteps, direct 1:1 shaft. */
#define MOTOR_TYPE_09_DEG 0u
#define MOTOR_POSITIVE_DIR 1u /* Emm 1=CCW. Confirm wood rotation from tailstock view. */
#define MOTOR_FEEDBACK_SIGN (-1) /* Default Emm CW-positive coordinate -> wood positive CCW. */
#define MOTOR_ACCELERATION 100u
#if MOTOR_ADDRESS < 1 || MOTOR_ADDRESS > 255
#error Motor address must not be the broadcast address
#endif
#if MOTOR_PULSES_PER_REV < 1 || MOTOR_PULSES_PER_REV > 1000000
#error Invalid motor pulse scale
#endif
#if MOTOR_POSITIVE_DIR > 1 || (MOTOR_FEEDBACK_SIGN != 1 && MOTOR_FEEDBACK_SIGN != -1)
#error Invalid motor direction configuration
#endif
#endif
