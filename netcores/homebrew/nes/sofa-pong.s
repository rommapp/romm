; Sofa Pong: an original two-player NES game used to test netplay.
; Up and down move a paddle, A makes it faster and lights it up.

OAM      = $0200
PPUCTRL  = $2000
PPUMASK  = $2001
PPUSTAT  = $2002
OAMADDR  = $2003
PPUSCROLL = $2005
PPUADDR  = $2006
PPUDATA  = $2007
OAMDMA   = $4014
JOY1     = $4016
JOY2     = $4017

BTN_A    = $80
BTN_UP   = $08
BTN_DOWN = $04

PADDLE_H = 32
TOP      = 24
BOTTOM   = 216
P1_X     = 16
P2_X     = 232

.segment "HEADER"
    .byte "NES", $1A, 2, 1, 0, 0
    .res 8, 0

.segment "ZEROPAGE"
.include "../common/pong-vars.inc"
ready:    .res 1

.segment "CODE"
palette:
    .byte $0F,$30,$10,$00, $0F,$30,$10,$00, $0F,$30,$10,$00, $0F,$30,$10,$00
    .byte $0F,$2A,$30,$1A, $0F,$26,$30,$16, $0F,$30,$30,$30, $0F,$38,$30,$28

reset:
    sei
    cld
    ldx #$40
    stx JOY2
    ldx #$FF
    txs
    inx
    stx PPUCTRL
    stx PPUMASK
    bit PPUSTAT
@wait1:
    bit PPUSTAT
    bpl @wait1
    txa
@clear:
    sta $00,x
    sta $0300,x
    sta $0400,x
    sta $0500,x
    sta $0600,x
    sta $0700,x
    inx
    bne @clear
    lda #$FF
@hide:
    sta OAM,x
    inx
    bne @hide
@wait2:
    bit PPUSTAT
    bpl @wait2

    lda #$3F
    sta PPUADDR
    lda #$00
    sta PPUADDR
    tax
@pal:
    lda palette,x
    sta PPUDATA
    inx
    cpx #32
    bne @pal

    ; Blank the nametable, then draw walls and the net.
    lda #$20
    sta PPUADDR
    lda #$00
    sta PPUADDR
    ldy #4
    ldx #0
    lda #14                 ; the empty tile
@blank:
    sta PPUDATA
    inx
    bne @blank
    dey
    bne @blank

    lda #$23
    sta PPUADDR
    lda #$C0
    sta PPUADDR
    lda #0
    ldx #64
@attributes:
    sta PPUDATA
    dex
    bne @attributes

    lda #$20
    ldx #$40
    jsr wall
    lda #$23
    ldx #$60
    jsr wall

    lda #%00000100          ; step 32 down
    sta PPUCTRL
    lda #$20
    sta PPUADDR
    lda #$70
    sta PPUADDR
    ldx #24
    lda #11
@net:
    sta PPUDATA
    dex
    bne @net

    lda #104
    sta paddle_y
    sta paddle_y+1
    jsr new_ball
    lda #1
    sta vel_x
    sta vel_y
    lda #$0F
    sta $4015

    bit PPUSTAT
    lda #%10000000
    sta PPUCTRL
main:
    lda ready
    beq main
    lda #0
    sta ready
    jsr read_pads
    jsr update
    jsr draw
    jmp main

wall:                       ; A:X is the address of one row
    sta PPUADDR
    stx PPUADDR
    ldx #32
    lda #10
@loop:
    sta PPUDATA
    dex
    bne @loop
    rts

read_pads:
    lda #1
    sta JOY1
    sta pad+1
    lsr a
    sta JOY1
@bit:
    lda JOY1
    lsr a
    rol pad
    lda JOY2
    lsr a
    rol pad+1
    bcc @bit
    rts

.include "../common/pong.inc"

sound:
    lda #%10011111
    sta $4000
    lda #$08
    sta $4001
    lda #$A0
    sta $4002
    lda #$08
    sta $4003
    lda #4
    sta beep
    rts

draw:
    lda beep
    beq @quiet
    dec beep
    bne @quiet
    lda #%00110000
    sta $4000
@quiet:
    ldy #0
    ldx #0
@paddle:
    lda #4
    sta tmp
    lda paddle_y,x
@segment:
    sta OAM,y
    pha
    lda #12
    sta OAM+1,y
    lda pad,x               ; the top bit is A
    asl a
    txa
    bcc @plain
    lda #3
@plain:
    sta OAM+2,y
    lda paddle_x,x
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

    lda ball_y
    sta OAM,y
    lda #13
    sta OAM+1,y
    lda #2
    sta OAM+2,y
    lda ball_x
    sta OAM+3,y
    rts

paddle_x:
    .byte P1_X, P2_X

nmi:
    pha
    txa
    pha
    lda #0
    sta OAMADDR
    lda #>OAM
    sta OAMDMA
    bit PPUSTAT
    lda #$20
    sta PPUADDR
    lda #$8C
    sta PPUADDR
    lda score
    sta PPUDATA
    bit PPUSTAT
    lda #$20
    sta PPUADDR
    lda #$93
    sta PPUADDR
    lda score+1
    sta PPUDATA
    lda #0
    sta PPUSCROLL
    sta PPUSCROLL
    lda #%10000000
    sta PPUCTRL
    lda #%00011110
    sta PPUMASK
    lda #1
    sta ready
    pla
    tax
    pla
irq:
    rti

.segment "VECTORS"
    .word nmi, reset, irq

.segment "CHARS"
.macro glyph a0,a1,a2,a3,a4,a5,a6,a7
    .byte a0,a1,a2,a3,a4,a5,a6,a7
    .res 8, 0
.endmacro
.include "../common/glyphs.inc"
