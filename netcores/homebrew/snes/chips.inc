; Optional cartridge chips, chosen with -D SA1, -D GSU or -D DSP1. Each gets
; work from the game every frame and its answer changes the game.

.ifdef SA1

MAP_MODE = $23
CHIPSET  = $35

chip_init:
    lda #$20                    ; hold the second processor
    sta $2200
    lda #<sa1_start
    sta $2203
    lda #>sa1_start
    sta $2204
    lda #$FF
    sta $2229
    lda #$80
    sta $2226
    stz $3000
    stz $3001
    stz $3002
    stz $3003
    stz $2200
    rts

chip:
    lda noise
    sta $3000
    lda $3002
    eor noise+1
    sta noise+1
    rts

sa1_start:                      ; runs without pause beside the main CPU
    sei
    clc
    xce
    sep #$30
    lda #$FF
    sta $222A
    lda #$80
    sta $2227
    stz $2250
@loop:
    rep #$20
.a16
    lda $3000
    sta $2251
    lda $3002
    ora #1
    sta $2253                   ; starts a signed 16x16 multiply
    nop
    bra :+
:   lda $2306
    adc $3002
    sta $3002
    sta $3010
    lda $2308
    sta f:$400010
    sep #$20
.a8
    bra @loop

.elseif .defined(GSU)

MAP_MODE = $20
CHIPSET  = $15

chip_init:
    ldx #0
@copy:                          ; the program runs from cartridge memory
    lda gsu_program,x
    sta f:SAVE+$100,x
    inx
    cpx #gsu_end - gsu_program
    bne @copy
    stz $303A                   ; the main CPU keeps the ROM
    stz $3037
    stz $3039
    lda #$08
    sta $3038                   ; plot to $2000
    lda #$70
    sta $3034
    rts

chip:
    lda $3030
    and #$20                    ; the last run may take several frames
    bne @busy
    stz $303A
    lda f:SAVE+$20
    eor noise+1
    sta noise+1
    lda noise
    sta f:SAVE+$20
    lda noise+1
    sta f:SAVE+$22
    lda #$08                    ; hand over the memory, 4-colour plots
    sta $303A
    lda #<$0100
    sta $301E
    lda #>$0100
    sta $301F
@busy:
    rts

gsu_program:
    .byte $02                   ; cache
    .byte $F0, $20, $00         ; iwt r0,#$0020
    .byte $13, $40              ; to r3; ldw (r0)
    .byte $F0, $22, $00
    .byte $14, $40              ; to r4; ldw (r0)
    .byte $A1, $00              ; ibt r1,#0
    .byte $A2, $10              ; ibt r2,#16
    .byte $FC, $00, $30         ; iwt r12,#$3000
    .byte $2F, $1D              ; move r13,r15
    .byte $B3, $13, $84         ; from r3; to r3; mult r4
    .byte $23, $54              ; with r3; add r4
    .byte $D4                   ; inc r4
    .byte $B3, $4E              ; from r3; color
    .byte $4C                   ; plot
    .byte $3C, $01              ; loop; nop
    .byte $3D, $4C              ; rpix
    .byte $F0, $20, $00
    .byte $B3, $30              ; from r3; stw (r0)
    .byte $00, $01              ; stop; nop
gsu_end:

.elseif .defined(DSP1)

MAP_MODE = $20
CHIPSET  = $05
DR       = $208000
SR       = $20C000

chip_init:
    rts

.macro dsp_wait
    .local wait
wait:
    lda f:SR
    bpl wait
.endmacro
.macro dsp_put value
    dsp_wait
    lda value
    sta f:DR
.endmacro

chip:                           ; a sine left unread until the next frame
    lda frame
    lsr a
    bcs dsp_read
    dsp_put #$04
    dsp_put noise
    dsp_put noise+1
    dsp_put frame
    dsp_put score
    rts
dsp_read:
    ldx #4
dsp_word:
    dsp_wait
    lda f:DR
    eor noise+1
    sta noise+1
    dex
    bne dsp_word
    dsp_put #$00                ; 16x16 multiply
    dsp_put noise
    dsp_put noise+1
    dsp_put ball_x
    dsp_put frame
    dsp_wait
    lda f:DR
    adc noise
    sta noise
    dsp_wait
    lda f:DR
    rts

.else

MAP_MODE = $20
CHIPSET  = $02

chip_init:
chip:
    rts

.endif
