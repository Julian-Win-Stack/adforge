# Picture progress in chat

The running frontend used synthetic poll responses and picture files so the capture could show the full flow without drawing a paid picture.

- 1440 × 900, a picture requested in chat. The progress frame and the finished image each measured 158.375 × 280px and sat at x 516, y 127.25. [Recording](asked-for-picture.webm)
- 1440 × 900, starting pictures for two ads. The frames appear in start order and the first picture lands while the second is still being drawn. [Recording](parallel-scene-pictures.webm)
- 1440 × 900, a draw that fails. The frame fades and the agent's message remains. [Recording](picture-not-made.webm)
- 390 × 844, a partially filled frame with reduced motion enabled. The percentage advances and the light band stays hidden. [Screenshot](phone-picture-in-progress.png)

Before this change, the same held draw showed the waiting line while the picture was being made. [Desktop before](before-1440.png) · [Phone before](before-390.png) · [Desktop progress frame](after-1440.png)
