; Sofa Pong for the SNES: mode 1 and mode 7 on one screen, HDMA, sprites, the
; SPC700 with echo, both hardware dividers, H/V interrupts and battery memory.
; Up and down move a paddle, A or B makes it faster.
.p816
.smart

PADDLE_H = 32
TOP      = 24
BOTTOM   = 208
P1_X     = 16
P2_X     = 232
BTN_UP   = $08
BTN_DOWN = $04
.ifdef SA1
SAVE     = $400000
.else
SAVE     = $700000
.endif

.segment "ZEROPAGE"
.include "../common/pong-vars.inc"
ready:    .res 1
note:     .res 1
sound_on: .res 1
noise:    .res 2            ; everything timing-dependent ends up here
angle:    .res 1
pointer:  .res 2
length:   .res 2

.segment "BSS"
OAM:      .res 544
WAVE:     .res 8

.segment "CODE"
.include "../common/pong.inc"
.include "spc.inc"
.include "chips.inc"

.macro glyph a0,a1,a2,a3,a4,a5,a6,a7
    .byte a0,a1,a2,a3,a4,a5,a6,a7
.endmacro
glyphs:
.include "../common/glyphs.inc"
glyphs_end:

palette:
    .word $1000, $7FFF, $4210, $0000
objects:
    .word $0000, $03FF, $001F, $7C00

sound:
    lda #5
    clc
    adc vel_y
    adc score
    sta note
    inc sound_on
    lda #4
    sta beep
    rts

reset:
    sei
    clc
    xce
    rep #$38
.a16
.i16
    ldx #$1FFF
    txs
    lda #$0000
    tcd
    sep #$30
.a8
.i8
    lda #$8F
    sta $2100
    ldx #0
@low:
    stz $00,x
    inx
    bne @low
    ldx #$33
@ppu:                           ; every PPU register but the VRAM port
    stz $2100,x
    dex
    cpx #$19
    bne @ppu
    ldx #$14
@ppu_low:
    cpx #$05
    bcc @ppu_done
    stz $2100,x
    dex
    bra @ppu_low
@ppu_done:
    stz $4200
    lda #$80
    sta $2115
    jsr upload_sound
    jsr load_video
    jsr load_save
    jsr chip_init

    lda #104
    sta paddle_y
    sta paddle_y+1
    jsr new_ball
    lda #1
    sta vel_x
    sta vel_y

    ; Backdrop gradient on channel 6, a waving BG1 on channel 7.
    lda #$03
    sta $4360
    lda #$21
    sta $4361
    lda #<gradient
    sta $4362
    lda #>gradient
    sta $4363
    stz $4364
    lda #$02
    sta $4370
    lda #$0D
    sta $4371
    lda #<wave_table
    sta $4372
    lda #>wave_table
    sta $4373
    stz $4374

    lda #$0F
    sta $2100
    lda #<200                   ; an interrupt at line 200, dot 128
    sta $4209
    stz $420A
    lda #128
    sta $4207
    stz $4208
    lda #$B1                    ; NMI, H/V IRQ, pad auto-read
    sta $4200
    cli
main:
    wai
    lda ready
    beq main
    stz ready
    jsr read_pads
    jsr update
    jsr mix
    jsr chip
    jsr talk
    jsr draw
    bra main

wave_table:
    .byte 60, 0, 0,  20, 2, 0,  20, 0, 0,  0

gradient:
    .repeat 13, i
    .byte 16, 0, 0, (i * 2) & $1F, $20 | (i << 2)
    .endrepeat
    .byte 0

; Player 2's hits come from reading the pad port by hand, player 1's from the
; automatic read, so both paths are used.
read_pads:
@busy:
    lda $4212
    lsr a
    bcs @busy
    ldx #1
@pad:
    txa
    asl a
    tay
    lda $4219,y                 ; B Y Sel Sta Up Dn Lt Rt
    sta tmp
    and #$0C
    sta pad,x
    lda tmp
    and #$80
    ora $4218,y                 ; A X L R
    and #$80
    ora pad,x
    sta pad,x
    dex
    bpl @pad
    lda #1
    sta $4016
    stz $4016
    lda $4017
    eor noise
    sta noise
    rts

; Feeds the dot counter, the SPC's tick and the maths units back into the game.
mix:
    lda $2137                   ; latch the beam position
    lda $213F
    lda $213C
    adc noise
    sta noise
    lda $213D
    eor noise+1
    sta noise+1
    lda $2141
    adc noise
    sta noise
    sta $4202                   ; 8x8 multiply
    lda $2142
    ora #3
    sta $4203
    nop
    nop
    nop
    lda $4216
    adc noise+1
    sta noise+1
    lda noise                   ; 16/8 divide
    sta $4204
    lda noise+1
    sta $4205
    lda frame
    ora #1
    sta $4206
    xba
    xba
    nop
    nop
    nop
    nop
    nop
    lda $4214
    eor $4216
    clc
    adc noise
    sta noise
    lda serve                   ; the serve varies with all of that
    cmp #20
    bne @done
    lda noise
    and #1
    bne @done
    jsr bounce_y
@done:
    lda score                   ; battery memory
    sta f:SAVE+2
    lda score+1
    sta f:SAVE+3
    lda noise
    sta f:SAVE+4
    lda frame
    sta f:SAVE+5
    rts

talk:
    lda sound_on
    cmp $2140                   ; still busy with the last one
    beq @done
    lda note
    sta $2141
    lda sound_on
    sta $2140
@done:
    rts

draw:
    ldy #0
    ldx #0
@paddle:
    lda #4
    sta tmp
    lda paddle_y,x
@segment:
    pha
    sta OAM+1,y
    lda paddle_x,x
    sta OAM,y
    lda #12
    sta OAM+2,y
    lda pad,x
    asl a
    lda #$30
    bcc @plain
    lda #$32
@plain:
    sta OAM+3,y
    iny
    iny
    iny
    iny
    pla
    clc
    adc #8
    dec tmp
    bne @segment
    inx
    cpx #2
    bne @paddle
    lda ball_x
    sta OAM,y
    lda ball_y
    sta OAM+1,y
    lda #13
    sta OAM+2,y
    lda #$34
    sta OAM+3,y
    rts
paddle_x:
    .byte P1_X, P2_X

nmi:
    rep #$30
.a16
.i16
    pha
    phx
    phy
    sep #$30
.a8
.i8
    lda $4210
    stz $2102
    stz $2103
    stz $4300                   ; sprites by DMA
    lda #$04
    sta $4301
    lda #<OAM
    sta $4302
    lda #>OAM
    sta $4303
    stz $4304
    lda #<544
    sta $4305
    lda #>544
    sta $4306
    lda #1
    sta $420B
    lda #$09                    ; mode 1 until the interrupt
    sta $2105
    lda #$11
    sta $212C
    lda #$8C                    ; the scores, at rows 4
    sta $2116
    lda #$04
    sta $2117
    lda score
    sta $2118
    stz $2119
    lda #$93
    sta $2116
    lda score+1
    sta $2118
    stz $2119
    lda frame                   ; BG1 waves a little
    lsr a
    lsr a
    lsr a
    and #1
    sta $210D
    stz $210D
    lda #$C0
    sta $420C
    lda #1
    sta ready
    rep #$30
.a16
.i16
    ply
    plx
    pla
    rti

; Below line 200 the screen turns into a rotating mode 7 floor.
irq:
.a8
.i8
    rep #$30
.a16
.i16
    pha
    sep #$20
.a8
    lda $4211
    lda #$07
    sta $2105
    inc angle
    lda angle
    sta $211B
    stz $211B
    lda noise
    sta $211C
    stz $211C
    stz $211D
    stz $211D
    lda #$40
    sta $211E
    lda #1
    sta $211E
    lda $2134                   ; the multiplier behind mode 7
    eor noise+1
    sta noise+1
    rep #$20
.a16
    pla
    rti
.a8
.i8

load_save:
    lda f:SAVE
    cmp #'S'
    beq @known
    lda #'S'
    sta f:SAVE
@known:
    lda f:SAVE+1
    inc a
    sta f:SAVE+1
    rts

load_video:
    rep #$10
.i16
    stz $2116
    stz $2117
    ldx #$8000                  ; clear video memory
@clear:
    stz $2118
    stz $2119
    dex
    bne @clear

    ldy #$1000                  ; the same tiles for BG1 and the sprites
    jsr tiles
    ldy #$2000
    jsr tiles

    ldy #$0400                  ; an empty screen, then walls and net
    sty $2116
    ldx #$0400
    lda #14
@blank:
    sta $2118
    stz $2119
    dex
    bne @blank
    ldy #$0440
    jsr wall
    ldy #$0720
    jsr wall
    lda #$81
    sta $2115
    ldy #$0470
    sty $2116
    ldx #20
    lda #11
@net:
    sta $2118
    stz $2119
    dex
    bne @net
    lda #$80
    sta $2115

    stz $2121
    ldx #0
@palette:
    lda palette,x
    sta $2122
    inx
    cpx #8
    bne @palette
    lda #$80
    sta $2121
    ldy #4
@object_row:
    ldx #0
@object:
    lda objects,x
    sta $2122
    inx
    cpx #8
    bne @object
    ldx #24
@rest:
    stz $2122
    dex
    bne @rest
    dey
    bne @object_row

    lda #$04
    sta $2107
    lda #$01
    sta $210B
    sta $2101
    lda #$20                    ; colour math tints the backdrop
    sta $2131
    lda #$84
    sta $2132

    ldx #0
    lda #$F0
@hide:
    sta OAM,x
    inx
    cpx #512
    bne @hide
@large:
    stz OAM,x
    inx
    cpx #544
    bne @large
    sep #$10
.i8
    rts

.i16
tiles:                          ; Y is the word address in video memory
    sty $2116
    ldx #0
@tile:
    ldy #8
@row:
    lda glyphs,x
    sta $2118
    stz $2119
    inx
    dey
    bne @row
    ldy #8
@high:
    stz $2118
    stz $2119
    dey
    bne @high
    cpx #glyphs_end - glyphs
    bne @tile
    rts

wall:
    sty $2116
    ldx #32
    lda #10
@loop:
    sta $2118
    stz $2119
    dex
    bne @loop
    rts

upload_sound:
    rep #$10
    ldx #$BBAA
@wait:
    cpx $2140
    bne @wait
    ldx #SPC_BASE
    stx $2142
    lda #1
    sta $2141
    lda #$CC
    sta $2140
@accepted:
    cmp $2140
    bne @accepted
    ldx #0
@byte:
    lda spc_start,x
    sta $2141
    txa
    sta $2140
@echoed:
    cmp $2140
    bne @echoed
    inx
    cpx #spc_end - spc_start
    bne @byte
    ldy #SPC_BASE
    sty $2142
    stz $2141
    inc a
    inc a
    bne @start
    inc a
@start:
    sta $2140
    sep #$10
.i8
    rts

.segment "HEADER"
    .byte "SOFA PONG            "
    .byte MAP_MODE, CHIPSET, $05, $03, $01, $00, $00
    .word $FFFF, $0000              ; checksum, not checked
    .res 4, 0
    .word irq, irq, irq, nmi, irq, irq
    .res 4, 0
    .word irq, irq, irq, irq, reset, irq
