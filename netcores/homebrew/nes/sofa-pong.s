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
pad:      .res 2
paddle_y: .res 2
score:    .res 2
ball_x:   .res 1
ball_y:   .res 1
vel_x:    .res 1            ; signed pixels a frame
vel_y:    .res 1
serve:    .res 1            ; frames until the ball moves
frame:    .res 1
beep:     .res 1
tmp:      .res 1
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

update:
    inc frame
    ldx #1
@paddle:
    lda #2
    sta tmp
    lda pad,x
    bpl @slow
    lda #4
    sta tmp
@slow:
    lda pad,x
    and #BTN_UP
    beq @not_up
    lda paddle_y,x
    sec
    sbc tmp
    cmp #TOP
    bcs @store_up
    lda #TOP
@store_up:
    sta paddle_y,x
@not_up:
    lda pad,x
    and #BTN_DOWN
    beq @not_down
    lda paddle_y,x
    clc
    adc tmp
    cmp #BOTTOM - PADDLE_H
    bcc @store_down
    lda #BOTTOM - PADDLE_H
@store_down:
    sta paddle_y,x
@not_down:
    dex
    bpl @paddle

    lda serve
    beq @moving
    dec serve
    rts
@moving:
    clc
    lda ball_x
    adc vel_x
    sta ball_x
    clc
    lda ball_y
    adc vel_y
    sta ball_y
    cmp #TOP
    bcs @not_top
    lda #TOP
    sta ball_y
    jsr bounce_y
@not_top:
    lda ball_y
    cmp #BOTTOM - 8
    bcc @not_bottom
    lda #BOTTOM - 8
    sta ball_y
    jsr bounce_y
@not_bottom:

    bit vel_x
    bpl @going_right
    lda ball_x
    cmp #P1_X + 8
    bcs @done
    cmp #P1_X - 4
    bcc @miss_left
    ldx #0
    jsr hits
    bcc @done
    jmp deflect
@miss_left:
    ldx #1
    jmp point
@going_right:
    lda ball_x
    cmp #P2_X - 8
    bcc @done
    cmp #P2_X + 4
    bcs @miss_right
    ldx #1
    jsr hits
    bcc @done
    jmp deflect
@miss_right:
    ldx #0
    jmp point
@done:
    rts

bounce_y:
    lda #0
    sec
    sbc vel_y
    sta vel_y
    rts

hits:                       ; carry set when paddle X touches the ball
    lda ball_y
    clc
    adc #8
    cmp paddle_y,x
    bcc @no
    lda paddle_y,x
    clc
    adc #PADDLE_H
    cmp ball_y
    bcc @no
    sec
    rts
@no:
    clc
    rts

deflect:                    ; reverse, one pixel faster up to four
    lda vel_x
    bmi @was_left
    cmp #4
    bcs @max_right
    adc #1
@max_right:
    sta tmp
    lda #0
    sec
    sbc tmp
    sta vel_x
    jmp @spin
@was_left:
    lda #0
    sec
    sbc vel_x
    cmp #4
    bcs @max_left
    adc #1
@max_left:
    sta vel_x
@spin:                      ; the part of the paddle hit sets the angle
    lda ball_y
    clc
    adc #4
    sec
    sbc paddle_y,x
    cmp #12
    bcc @up
    cmp #21
    bcs @down
    lda vel_y
    jmp sound
@up:
    lda #$FE
    sta vel_y
    jmp sound
@down:
    lda #2
    sta vel_y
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

point:
    inc score,x
    lda score,x
    cmp #10
    bcc @keep
    lda #0
    sta score
    sta score+1
@keep:
    txa
    bne @to_left
    lda #1
    bne @go
@to_left:
    lda #$FF
@go:
    sta vel_x
    lda frame               ; the serve angle depends on when it happened
    lsr a
    lda #1
    bcc @angle
    lda #$FF
@angle:
    sta vel_y
new_ball:
    lda #124
    sta ball_x
    lda #116
    sta ball_y
    lda #40
    sta serve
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
    txa
    bit pad                 ; N is player one's A
    cpx #0
    beq @one
    bit pad+1
@one:
    bpl @plain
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
    glyph $7E,$66,$66,$66,$66,$66,$7E,$00
    glyph $18,$38,$18,$18,$18,$18,$7E,$00
    glyph $7E,$06,$06,$7E,$60,$60,$7E,$00
    glyph $7E,$06,$06,$3E,$06,$06,$7E,$00
    glyph $66,$66,$66,$7E,$06,$06,$06,$00
    glyph $7E,$60,$60,$7E,$06,$06,$7E,$00
    glyph $7E,$60,$60,$7E,$66,$66,$7E,$00
    glyph $7E,$06,$0C,$18,$18,$18,$18,$00
    glyph $7E,$66,$66,$7E,$66,$66,$7E,$00
    glyph $7E,$66,$66,$7E,$06,$06,$7E,$00
    glyph $00,$00,$FF,$FF,$FF,$FF,$00,$00   ; 10 wall
    glyph $18,$18,$18,$18,$00,$00,$00,$00   ; 11 net
    glyph $FF,$FF,$FF,$FF,$FF,$FF,$FF,$FF   ; 12 paddle
    glyph $3C,$7E,$FF,$FF,$FF,$FF,$7E,$3C   ; 13 ball
    glyph $00,$00,$00,$00,$00,$00,$00,$00
