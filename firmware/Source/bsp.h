#ifndef BSP_H
#define BSP_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
void board_init(void);
uint32_t millis(void);
void delay(uint32_t ms);
void uart_text(const char *s);
void uart_uint(uint32_t n);
void uart_hex(uint8_t n);
void uart_set_logging(int enabled);
void uart_write_raw(const char *s);
int uart_rx_byte(void); /* -1=empty; -2=overflow/framing error, discard partial frame. */
int motor_uart_rx_byte(void);
int motor_uart_write(const uint8_t *data, unsigned count);
void led_toggle(void);
uint8_t board_buttons_pressed(void); /* bit0=PA0 start, bit1=PA1 stop, active LOW. */
int i2c_recover(void);
int i2c_write(uint8_t address, const uint8_t *data, uint8_t count);
int i2c_read(uint8_t address, uint8_t *data, uint8_t count);
uint8_t i2c_lines(void); /* bit 0=SCL, bit 1=SDA; idle=3 */
#ifdef __cplusplus
}
#endif
#endif
