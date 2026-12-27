; Sofa Pong for the PC Engine: sprites, raster interrupts, video memory DMA,
; the timer interrupt streaming a voice, all PSG features, pads on a multitap.
; Up and down move a paddle, I makes it faster.

PADDLE_H = 32
TOP      = 24
BOTTOM   = 208
P1_X     = 16
P2_X     = 232
BTN_UP   = $08
BTN_DOWN = $04

VDC      = $0000
VDC_DATA = $0002
VCE_CTRL = $0400
VCE_ADDR = $0402
VCE_DATA = $0404
PSG      = $0800
TIMER    = $0C00
PADS     = $1000
IRQ_MASK = $1402
IRQ_ACK  = $1403

.segment "ZEROPAGE"
.include "../common/pong-vars.inc"
ready:    .res 1
noise:    .res 2
ticks:    .res 1
line:     .res 1
pointer:  .res 2
register: .res 1

.segment "BSS"
SPRITES:  .res 24

.segment "CODE"
.include "../common/pong.inc"

.macro glyph a0,a1,a2,a3,a4,a5,a6,a7
    .byte a0,a1,a2,a3,a4,a5,a6,a7
.endmacro
glyphs:
.include "../common/glyphs.inc"

.macro vdc number, value
    st0 #number
    st1 #<(value)
    st2 #>(value)
.endmacro
.macro select number                ; the interrupt puts this register back
    lda #number
    sta register
    sta a:VDC
.endmacro

reset:
    sei
    csh
    cld
    lda #$FF
    tam #$01
    lda #$F8
    tam #$02
    ldx #$FF
    txs
    stz $2000
    tii $2000, $2001, $1FFF
    lda a:VDC
    stz VCE_CTRL
    stz VCE_CTRL+1

    vdc $05, $0000
    vdc $07, $0000
    vdc $08, $0000
    vdc $09, $0000
    vdc $0A, $0202
    vdc $0B, $031F
    vdc $0C, $1702
    vdc $0D, $00DF
    vdc $0E, $000C
    vdc $0F, $0010                  ; copy the sprite table every frame
    vdc $13, $7F00
    jsr load_video
    jsr load_sound

    lda #104
    sta paddle_y
    sta paddle_y+1
    jsr new_ball
    lda #1
    sta vel_x
    sta vel_y
    lda #64 + 96
    sta line
    vdc $06, 64 + 96
    vdc $05, $00CD
    select $02
    lda #6                          ; about 1 kHz
    sta TIMER
    lda #1
    sta TIMER+1
    stz IRQ_MASK
    cli
main:
    lda ready
    beq main
    stz ready
    jsr read_pads
    jsr update
    jsr mix
    jsr draw
    bra main

read_pads:
    lda #1
    sta PADS
    lda #3
    sta PADS
    jsr settle
    ldx #0
@pad:
    lda #1
    sta PADS
    jsr settle
    lda PADS                        ; left, down, right, up, all inverted
    sta tmp
    stz PADS
    jsr settle
    lda PADS                        ; run, select, II, I
    lsr a
    lda #0
    bcs @slow
    ora #$80
@slow:
    bbs0 tmp, @not_up
    ora #BTN_UP
@not_up:
    bbs2 tmp, @not_down
    ora #BTN_DOWN
@not_down:
    sta pad,x
    inx
    cpx #2
    bne @pad
    rts
settle:
    pha
    pla
    nop
    nop
    rts

; Feeds the timer, the voice counter and video memory back into the game.
mix:
    lda TIMER
    adc noise
    adc ticks
    sta noise
    lda frame
    and #$1F
    sta tmp
    php
    sei
    st0 #$00                        ; the same word is written and read
    lda tmp
    sta a:VDC_DATA
    lda #$08
    sta a:VDC_DATA+1
    st0 #$01
    lda tmp
    sta a:VDC_DATA
    lda #$08
    sta a:VDC_DATA+1
    st0 #$02
    lda a:VDC_DATA
    eor noise+1
    rol a
    sta noise+1
    lda a:VDC_DATA+1
    lda noise
    sta a:VDC_DATA
    lda noise+1
    sta a:VDC_DATA+1
    vdc $10, $0800                  ; memory to memory
    vdc $11, $0880
    vdc $12, $001F
    select $02
    plp
    lda serve
    cmp #20
    bne @done
    lda noise
    and #1
    bne @done
    jsr bounce_y
@done:
    lda beep
    beq @quiet
    dec beep
    bne @quiet
    php
    sei
    stz PSG
    lda #$80
    sta PSG+4
    lda #4
    sta PSG
    lda #$80
    sta PSG+4
    plp
@quiet:
    rts

sound:
    php
    sei
    lda #1                          ; channel 1 bends channel 0
    sta PSG
    lda #$20
    sta PSG+2
    stz PSG+3
    lda #$88
    sta PSG+4
    stz PSG
    lda ball_y
    sta PSG+2
    lda #2
    sta PSG+3
    lda #$9F
    sta PSG+4
    lda #$08
    sta PSG+8
    lda #$01
    sta PSG+9
    lda #4                          ; channel 4 hisses
    sta PSG
    lda #$94
    sta PSG+7
    lda #$9C
    sta PSG+4
    plp
    lda #6
    sta beep
    rts

draw:
    php
    sei
    ldy #0
    ldx #0
@paddle:
    lda paddle_y,x
    clc
    adc #64
    sta SPRITES,y
    cla
    adc #0
    sta SPRITES+1,y
    lda paddle_x,x
    clc
    adc #32
    sta SPRITES+2,y
    cla
    adc #0
    sta SPRITES+3,y
    lda #$00                        ; pattern $100, 16 by 32
    sta SPRITES+4,y
    lda #$01
    sta SPRITES+5,y
    lda pad,x
    rol a
    cla
    rol a
    ora #$80
    sta SPRITES+6,y
    lda #$10
    sta SPRITES+7,y
    tya
    clc
    adc #8
    tay
    inx
    cpx #2
    bne @paddle
    lda ball_y
    clc
    adc #64
    sta SPRITES+16
    cla
    adc #0
    sta SPRITES+17
    lda ball_x
    clc
    adc #32
    sta SPRITES+18
    cla
    adc #0
    sta SPRITES+19
    lda #$08
    sta SPRITES+20
    lda #$01
    sta SPRITES+21
    lda #$82
    sta SPRITES+22
    stz SPRITES+23
    plp
    rts
paddle_x:
    .byte P1_X, P2_X

; The picture chip: vertical blank, raster lines and sprite collisions.
irq1:
    pha
    phx
    phy
    lda a:VDC
    tax
    and #$01
    beq @no_touch
    inc noise                       ; sprite 0 touched something
@no_touch:
    txa
    and #$04
    beq @no_line
    lda line
    lsr a
    lsr a
    lsr a
    and #3
    st0 #$07
    sta a:VDC_DATA
    st2 #0
    lda line
    clc
    adc #8
    sta line
    st0 #$06
    sta a:VDC_DATA
    st2 #0
@no_line:
    txa
    and #$20
    beq @done
    lda #64 + 96
    sta line
    vdc $06, 64 + 96
    vdc $07, $0000
    vdc $00, $7F00
    st0 #$02
    tia SPRITES, VDC_DATA, 24
    vdc $00, 4 * 32 + 12
    st0 #$02
    lda score
    sta a:VDC_DATA
    st2 #$01
    vdc $00, 4 * 32 + 19
    st0 #$02
    lda score+1
    sta a:VDC_DATA
    st2 #$01
    lda #1
    sta ready
@done:
    lda register
    sta a:VDC
    ply
    plx
    pla
    rti

; A voice made of the program's own tiles, sample by sample.
timer:
    pha
    phx
    stz IRQ_ACK
    inc ticks
    ldx ticks
    lda #5
    sta PSG
    lda #$DF
    sta PSG+4
    lda glyphs,x
    and #$1F
    sta PSG+6
    plx
    pla
irq2:
nmi:
    rti

load_sound:
    lda #$FF
    sta PSG+1
    ldx #5
@channel:
    stx PSG
    stz PSG+4
    lda #$FF
    sta PSG+5
    ldy #32
@wave:
    tya
    and #$1F
    sta PSG+6
    dey
    bne @wave
    dex
    bpl @channel
    rts

load_video:
    vdc $00, $0000                  ; an empty map
    st0 #$02
    ldy #4
@clear_page:
    ldx #0
@clear:
    st1 #14
    st2 #$01
    inx
    bne @clear
    dey
    bne @clear_page
    vdc $00, $0800                  ; something for mix to read
    st0 #$02
    ldx #0
@seed:
    st1 #$5A
    st2 #$C3
    inx
    bne @seed

    vdc $00, $1000                  ; tiles $100 and up
    st0 #$02
    lda #<glyphs
    sta pointer
    lda #>glyphs
    sta pointer+1
    ldx #15
@tile:
    cly
@row:
    lda (pointer),y
    sta a:VDC_DATA
    st2 #0
    iny
    cpy #8
    bne @row
@high:
    st1 #0
    st2 #0
    dey
    bne @high
    lda pointer
    clc
    adc #8
    sta pointer
    bcc @same_page
    inc pointer+1
@same_page:
    dex
    bne @tile

    vdc $00, $2000                  ; the paddle, then the ball
    st0 #$02
    ldy #4
@cell:
    ldx #16
@solid:
    st1 #$00
    st2 #$FF
    dex
    bne @solid
    ldx #48
@rest:
    st1 #0
    st2 #0
    dex
    bne @rest
    dey
    bne @cell
    vdc $00, $2100
    st0 #$02
    ldx #0
@ball:
    st1 #0
    lda glyphs + 13 * 8,x
    sta a:VDC_DATA+1
    inx
    cpx #8
    bne @ball
    ldx #56
@ball_rest:
    st1 #0
    st2 #0
    dex
    bne @ball_rest

    vdc $00, 2 * 32                 ; walls and net
    jsr wall
    vdc $00, 26 * 32
    jsr wall
    vdc $05, $0800                  ; step 32 down
    vdc $00, 3 * 32 + 16
    st0 #$02
    ldx #23
@net:
    st1 #11
    st2 #$01
    dex
    bne @net
    vdc $05, $0000

    stz VCE_ADDR
    stz VCE_ADDR+1
    lda #$02
    sta VCE_DATA
    stz VCE_DATA+1
    lda #$FF
    sta VCE_DATA
    lda #$01
    sta VCE_DATA+1
    ldx #0
@sprite_colour:                     ; colour 1 of three sprite palettes
    txa
    asl a
    asl a
    asl a
    asl a
    ora #1
    sta VCE_ADDR
    lda #$01
    sta VCE_ADDR+1
    lda sprite_colours,x
    sta VCE_DATA
    lda #$01
    sta VCE_DATA+1
    inx
    cpx #3
    bne @sprite_colour
    rts
sprite_colours:
    .byte $F8, $38, $C7

wall:
    st0 #$02
    ldx #32
@loop:
    st1 #10
    st2 #$01
    dex
    bne @loop
    rts

.segment "VECTORS"
    .word irq2, irq1, timer, nmi, reset
