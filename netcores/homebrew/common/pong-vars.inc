; Zero-page variables of pong.inc.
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
