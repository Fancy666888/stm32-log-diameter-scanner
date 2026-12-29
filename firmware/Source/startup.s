/* Minimal STM32F103C8T6 startup, Arm Compiler 6 integrated assembler. */
.syntax unified
.cpu cortex-m3
.thumb
.eabi_attribute 24, 1
.eabi_attribute 25, 1
.section STACK,"aw",%nobits
.balign 8
__stack_base:
.space 0x800
.global __initial_sp
__initial_sp:
.section HEAP,"aw",%nobits
.balign 8
.global __heap_base, __heap_limit
__heap_base:
.space 0x200
__heap_limit:
.section RESET,"a",%progbits
.balign 4
.global __Vectors
__Vectors:
.word __initial_sp, Reset_Handler
.word Default_Handler, Default_Handler, Default_Handler, Default_Handler
.word Default_Handler, 0, 0, 0, 0, Default_Handler, Default_Handler, 0
.word Default_Handler, SysTick_Handler
.rept 37
.word Default_Handler
.endr
.word USART1_IRQHandler
.word Default_Handler /* IRQ38: USART2 unused. */
.word USART3_IRQHandler
.rept 3
.word Default_Handler
.endr
.section .text.Reset_Handler,"ax",%progbits
.balign 2
.global Reset_Handler
.type Reset_Handler,%function
.thumb_func
Reset_Handler:
    bl SystemInit
    b __main
.size Reset_Handler, .-Reset_Handler
.section .text.Default_Handler,"ax",%progbits
.balign 2
.global Default_Handler
.type Default_Handler,%function
.thumb_func
Default_Handler:
    b .
.size Default_Handler, .-Default_Handler
.section .text.__user_initial_stackheap,"ax",%progbits
.balign 2
.global __user_initial_stackheap
.type __user_initial_stackheap,%function
.thumb_func
__user_initial_stackheap:
    ldr r0, =__heap_base
    ldr r1, =__initial_sp
    ldr r2, =__heap_limit
    ldr r3, =__stack_base
    bx lr
.size __user_initial_stackheap, .-__user_initial_stackheap
