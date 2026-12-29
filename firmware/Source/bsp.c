#include "bsp.h"
#include "test_config.h"
/* Standalone firmware: never use debugger/semihosting services. */
__asm(".global __use_no_semihosting\n");
__asm(".global __ARM_use_no_argv\n");
void _sys_exit(int status) { (void)status; for (;;) {} }
void _ttywrch(int ch) { (void)ch; }
#define REG(a) (*(volatile uint32_t *)(a))
#define RCC_CR REG(0x40021000u)
#define RCC_CFGR REG(0x40021004u)
#define RCC_APB2ENR REG(0x40021018u)
#define RCC_APB1ENR REG(0x4002101Cu)
#define GPIOA_CRL REG(0x40010800u)
#define GPIOA_IDR REG(0x40010808u)
#define GPIOA_BSRR REG(0x40010810u)
#define GPIOA_CRH REG(0x40010804u)
#define GPIOB_CRL REG(0x40010C00u)
#define GPIOB_CRH REG(0x40010C04u)
#define GPIOB_IDR REG(0x40010C08u)
#define GPIOB_ODR REG(0x40010C0Cu)
#define GPIOB_BSRR REG(0x40010C10u)
#define USART1_SR REG(0x40013800u)
#define USART1_DR REG(0x40013804u)
#define USART1_BRR REG(0x40013808u)
#define USART1_CR1 REG(0x4001380Cu)
#define USART3_SR REG(0x40004800u)
#define USART3_DR REG(0x40004804u)
#define USART3_BRR REG(0x40004808u)
#define USART3_CR1 REG(0x4000480Cu)
#define CYCCNT REG(0xE0001004u)
static volatile uint32_t ticks;
static int logging_enabled = 1;
static volatile uint16_t rx_head, rx_tail;
static volatile uint8_t rx_error;
static uint8_t rx_bytes[512];
static uint8_t motor_rx_bytes[128];
static volatile uint16_t motor_rx_head, motor_rx_tail;
static volatile uint8_t motor_rx_error;

void USART3_IRQHandler(void)
{
    uint32_t status = USART3_SR;
    if (status & 0x2Fu) {
        uint8_t value = (uint8_t)USART3_DR;
        uint16_t next = (uint16_t)((motor_rx_head+1u)&127u);
        if ((status & 0x0Fu) || next == motor_rx_tail) motor_rx_error = 1;
        else { motor_rx_bytes[motor_rx_head] = value; motor_rx_head = next; }
    }
}
int motor_uart_rx_byte(void)
{
    uint8_t value;
    if (motor_rx_error) { motor_rx_tail = motor_rx_head; motor_rx_error = 0; return -2; }
    if (motor_rx_head == motor_rx_tail) return -1;
    value = motor_rx_bytes[motor_rx_tail]; motor_rx_tail = (uint16_t)((motor_rx_tail+1u)&127u);
    return value;
}
int motor_uart_write(const uint8_t *data, unsigned count)
{
    unsigned i;
    for (i = 0; i < count; ++i) {
        uint32_t start = millis();
        while (!(USART3_SR & (1u << 7))) if ((uint32_t)(millis()-start) >= 2u) return 0;
        USART3_DR = data[i];
    }
    return 1;
}

void USART1_IRQHandler(void)
{
    uint32_t status = USART1_SR;
    if (status & 0x2Fu) {
        uint8_t value = (uint8_t)USART1_DR; /* SR then DR clears RXNE/ORE/FE/NE/PE. */
        uint16_t next = (uint16_t)((rx_head + 1u) & 511u);
        if (status & 0x0Fu) rx_error = 1;
        else if (next == rx_tail) rx_error = 1;
        else { rx_bytes[rx_head] = value; rx_head = next; }
    }
}
int uart_rx_byte(void)
{
    uint8_t value;
    if (rx_error) { rx_tail = rx_head; rx_error = 0; return -2; }
    if (rx_head == rx_tail) return -1;
    value = rx_bytes[rx_tail]; rx_tail = (uint16_t)((rx_tail + 1u) & 511u);
    return value;
}
void uart_set_logging(int enabled) { logging_enabled = enabled; }

/* Called before the C runtime. Do not access initialized globals here. */
void SystemInit(void)
{
    RCC_CR |= 1u; /* HSI ON, preserve factory HSI trim */
    while (!(RCC_CR & 2u)) {}
    RCC_CFGR &= ~3u;
    while (RCC_CFGR & 12u) {}
    RCC_CFGR = 0u; /* HCLK=PCLK1=PCLK2=HSI=8 MHz */
    RCC_CR &= ~((1u << 24) | (1u << 16) | (1u << 19));
    REG(0xE000ED08u) = 0x08000000u; /* VTOR */
}
void SysTick_Handler(void) { ++ticks; }
uint32_t millis(void) { return ticks; }
void delay(uint32_t ms)
{
    uint32_t start = millis();
    while ((uint32_t)(millis() - start) < ms) {}
}
static void delay_us(uint32_t us)
{
    uint32_t start = CYCCNT;
    while ((uint32_t)(CYCCNT - start) < us * 8u) {}
}
void board_init(void)
{
    RCC_APB2ENR |= (1u << 0) | (1u << 2) | (1u << 3) | (1u << 14);
    /* Schematic: KEY1=PA0, KEY2=PA1, external 10k pull-up to 3V3,
       each switch closes to GND. Internal pull-ups also keep unpressed inputs high. */
    GPIOA_BSRR = 3u;
    GPIOA_CRL = (GPIOA_CRL & ~0xFFu) | 0x88u;
    /* Board 4-pin sensor header: 1=GND, 2=+5V, 3=PB6/SCL, 4=PB7/SDA.
       PB6/PB7: 2 MHz GPIO open drain (nibble 0x6). Never drive HIGH. */
    GPIOB_BSRR = (1u << 6) | (1u << 7);
    GPIOB_CRL = (GPIOB_CRL & 0x00FFFFFFu) | 0x66000000u;
    /* Verified board LED2 via R13: PB8, active HIGH. */
    GPIOB_CRH = (GPIOB_CRH & ~15u) | 2u;
    GPIOB_BSRR = 1u << 24;
    /* Board debug header: 1=GND, 2=PA9/TX, 3=PA10/RX.
       PA9 TX AF push pull, PA10 RX floating input. */
    GPIOA_CRH = (GPIOA_CRH & ~0xFF0u) | 0x4A0u;
    USART1_BRR = LOG_V1_MODE ? 69u : 833u; /* 8 MHz / 115200 or original 9600. */
    USART1_CR1 = (1u << 13) | (1u << 3) | (1u << 2) | (1u << 5);
    REG(0xE000E104u) = (1u << (37u - 32u)); /* NVIC USART1 IRQ37, RXNE interrupt. */
#if LOG_V1_MODE
    RCC_APB1ENR |= (1u << 18); /* USART3 clock, PCLK1=8MHz in this BSP. */
    GPIOB_CRH = (GPIOB_CRH & ~0xFF00u) | 0x4A00u; /* Default USART3: PB10=TX AF push-pull, PB11=RX input. */
    USART3_BRR = 69u; /* Motor TTL: nominal 115200 8N1, no flow control. */
    USART3_CR1 = (1u << 13) | (1u << 3) | (1u << 2) | (1u << 5);
    REG(0xE000E104u) = (1u << (39u - 32u)); /* NVIC USART3 IRQ39. */
#endif
    REG(0xE000EDFCu) |= 1u << 24; /* trace enable for DWT */
    CYCCNT = 0u;
    REG(0xE0001000u) |= 1u;
    REG(0xE000E014u) = 7999u;
    REG(0xE000E018u) = 0u;
    REG(0xE000E010u) = 7u; /* SysTick 1 ms, IRQ enabled */
}
void uart_write_raw(const char *s)
{
    while (*s) {
        while (!(USART1_SR & (1u << 7))) {}
        USART1_DR = (uint8_t)*s++;
    }
}
void uart_text(const char *s) { if (logging_enabled) uart_write_raw(s); }
void uart_uint(uint32_t n)
{
    char b[11]; uint8_t i = 10;
    b[i] = 0;
    do { b[--i] = (char)('0' + n % 10u); n /= 10u; } while (n);
    uart_text(&b[i]);
}
void uart_hex(uint8_t n)
{
    const char *hex = "0123456789ABCDEF";
    char b[3] = {hex[n >> 4], hex[n & 15u], 0}; uart_text(b);
}
uint8_t board_buttons_pressed(void) { return (uint8_t)(~GPIOA_IDR & 3u); }
void led_toggle(void) { GPIOB_ODR ^= 1u << 8; }
static void scl_low(void) { GPIOB_BSRR = 1u << 22; }
static void sda_low(void) { GPIOB_BSRR = 1u << 23; }
static void sda_release(void) { GPIOB_BSRR = 1u << 7; }
static int sda_high(void) { return (GPIOB_IDR & (1u << 7)) != 0; }
static int scl_release(void)
{
    uint32_t start = CYCCNT;
    GPIOB_BSRR = 1u << 6;
    while (!(GPIOB_IDR & (1u << 6))) {
        if ((uint32_t)(CYCCNT - start) >= 16000u) return 0;
    }
    return 1;
}
uint8_t i2c_lines(void) { return (uint8_t)((GPIOB_IDR >> 6) & 3u); }
static int stop(void)
{
    scl_low(); sda_low(); delay_us(5);
    int ok = scl_release(); delay_us(5);
    sda_release(); delay_us(5);
    return ok && sda_high();
}
int i2c_recover(void)
{
    sda_release();
    if (!scl_release()) return 0;
    for (uint8_t i = 0; i < 9 && !sda_high(); ++i) {
        scl_low(); delay_us(5);
        if (!scl_release()) return 0;
        delay_us(5);
    }
    return stop();
}
static int start(void)
{
    sda_release();
    if (!scl_release()) return 0;
    delay_us(5);
    if (!sda_high()) return 0;
    sda_low(); delay_us(5); scl_low();
    return 1;
}
static int send_byte(uint8_t b)
{
    for (uint8_t bit = 0; bit < 8; ++bit) {
        if (b & 0x80u) sda_release(); else sda_low();
        delay_us(5);
        if (!scl_release()) return 0;
        delay_us(5); scl_low(); b <<= 1;
    }
    sda_release(); delay_us(5);
    if (!scl_release()) return 0;
    delay_us(5); int ack = !sda_high(); scl_low();
    return ack;
}
static int receive_byte(uint8_t *b, int ack)
{
    *b = 0; sda_release();
    for (uint8_t bit = 0; bit < 8; ++bit) {
        delay_us(5);
        if (!scl_release()) return 0;
        delay_us(5); *b = (uint8_t)((*b << 1) | sda_high()); scl_low();
    }
    if (ack) sda_low(); else sda_release();
    delay_us(5);
    if (!scl_release()) return 0;
    delay_us(5); scl_low(); sda_release();
    return 1;
}
int i2c_write(uint8_t address, const uint8_t *data, uint8_t count)
{
    int ok = start();
    if (ok) ok = send_byte((uint8_t)(address << 1));
    for (uint8_t i = 0; ok && i < count; ++i) ok = send_byte(data[i]);
    int stopped = stop(); return ok && stopped;
}
int i2c_read(uint8_t address, uint8_t *data, uint8_t count)
{
    int ok = start();
    if (ok) ok = send_byte((uint8_t)((address << 1) | 1u));
    for (uint8_t i = 0; ok && i < count; ++i)
        ok = receive_byte(&data[i], i + 1u < count);
    int stopped = stop(); return ok && stopped;
}
