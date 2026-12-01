# Show the Producer the product library

Approved in the [agent rebuild spec](https://github.com/Julian-Win-Stack/adforge/issues/810) and [ticket #822](https://github.com/Julian-Win-Stack/adforge/issues/822). Amends the photo cap and display from [0016](0016-producer-sees-the-product-photos.md).

The Producer proposes ideas and plans shots. It needs to see the pictures it can use, including frames from the shop's videos and pictures made during the chat.

The page answer includes video moments and transcripts alongside the page text. It shows the library on numbered sheets with up to four labelled pictures apiece, using the same sheet renderer as the planner. `see_page` gives the current library again. Sheets have stable keys based on their contents, so a sheet that reappears in a later answer is shown only with that answer.

The newest page or library answer remains visible when the conversation folds. A direct look's latest answer takes the remaining room first when it returns images, followed by up to 30 images from older answers, newest first. The whole request stays within the provider's 50-image limit. Answers whose images leave the context give the Producer the tool to call to see them again. The stored answers remain available.
