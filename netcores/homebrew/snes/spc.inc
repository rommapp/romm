; The sound program, uploaded to the SPC700. ca65 does not know that processor,
; so its instructions are macros. It plays three voices with echo and answers
; the main CPU with its own tick, so the two processors steer each other.

SPC_BASE = $0200
.define OFFSET(label) (label - spc_start + SPC_BASE)

.macro spc_movi reg, value          ; mov reg,#value
    .byte $8F, value, reg
.endmacro
.macro spc_dsp reg, value
    spc_movi $F2, reg
    spc_movi $F3, value
.endmacro
.macro spc_branch opcode, target
    .local here
here:
    .byte opcode, <(target - here - 2)
.endmacro

spc_start:
    .byte $20                       ; clrp
    .byte $CD, 0                    ; mov x,#0
spc_setup:
    .byte $F5, <OFFSET(dsp_setup), >OFFSET(dsp_setup)
    .byte $C4, $F2                  ; mov $F2,a
    .byte $3D                       ; inc x
    .byte $F5, <OFFSET(dsp_setup), >OFFSET(dsp_setup)
    .byte $C4, $F3
    .byte $3D
    .byte $C8, dsp_setup_end - dsp_setup
    spc_branch $D0, spc_setup          ; bne
    spc_movi $FA, 100               ; timer 0 at 80 Hz
    spc_movi $FC, 3                 ; timer 2 at 21 kHz
    spc_movi $F1, $05
spc_main:
    .byte $E4, $FF                  ; mov a,$FF: timer 2 moves the noise pitch
    .byte $60, $84, $12, $C4, $12   ; clrc; adc a,$12; mov $12,a
    .byte $E4, $FD                  ; mov a,$FD
    spc_branch $F0, spc_command        ; beq
    .byte $AB, $10                  ; inc $10
    .byte $E4, $12
    .byte $C4, $F6                  ; mov $F6,a
    .byte $E4, $10
    .byte $C4, $F5
    spc_movi $F2, $12               ; voice 1 pitch low
    .byte $C4, $F3
spc_command:
    .byte $E4, $F4
    .byte $64, $11                  ; cmp a,$11
    spc_branch $F0, spc_main
    .byte $C4, $11
    .byte $C4, $F4
    .byte $E4, $F5
    spc_movi $F2, $03               ; voice 0 pitch high
    .byte $C4, $F3
    spc_dsp $4C, $07                ; key on
    spc_branch $2F, spc_main           ; bra

dsp_setup:
    .byte $6C, $20                  ; echo writes off while it is set up
    .byte $5C, $FF,  $5D, $03,  $6D, $20,  $7D, $02
    .byte $0C, $60,  $1C, $60,  $2C, $30,  $3C, $D0,  $0D, $50
    .byte $4D, $07,  $2D, $02,  $3D, $04
    .byte $0F, $58,  $1F, $20,  $2F, $10,  $3F, $00
    .byte $4F, $00,  $5F, $F8,  $6F, $00,  $7F, $00
    .byte $00, $40,  $01, $30,  $02, $00,  $03, $08,  $04, $00,  $05, $AE,  $06, $72
    .byte $10, $30,  $11, $40,  $12, $00,  $13, $05,  $14, $01,  $15, $00,  $17, $5F
    .byte $20, $18,  $21, $18,  $22, $00,  $23, $04,  $24, $00,  $25, $BF,  $26, $94
    .byte $5C, $00,  $6C, $18
dsp_setup_end:

    .res $0100 - (* - spc_start), 0
    ; $0300: the sample directory
    .word $0310, $0310,  $0322, $0322
    .res $0110 - (* - spc_start), 0
    ; $0310: a square wave, its second half through filter 1
    .byte $B0, $77,$77,$77,$77, $99,$99,$99,$99
    .byte $97, $12,$34,$56,$77, $98,$AA,$CC,$EF
    ; $0322: a buzz through filter 2
    .byte $AB, $01,$23,$45,$67, $76,$54,$32,$10
spc_end:
