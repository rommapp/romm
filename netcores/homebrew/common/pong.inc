; The rules of Sofa Pong for the 6502 family. The including file defines
; PADDLE_H, TOP, BOTTOM, P1_X, P2_X, the zero-page variables and `sound`.
; Pads read A in bit 7, up in bit 3 and down in bit 2.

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
    jmp sound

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
    jmp sound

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
