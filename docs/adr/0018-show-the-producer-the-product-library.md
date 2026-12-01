# Show the Producer the product library

[0021](0021-producer-sees-media-directly.md) updates the picture budget when the Producer inspects media directly.

Approved in the [agent rebuild spec](https://github.com/Julian-Win-Stack/adforge/issues/810) and [ticket #822](https://github.com/Julian-Win-Stack/adforge/issues/822). Amends the photo cap and display from [0016](0016-producer-sees-the-product-photos.md).

The Producer proposes ideas and plans shots. It needs to see the pictures it can use, including frames from the shop's videos and pictures made during the chat.

The page answer includes video moments and transcripts alongside the page text. It shows the library on numbered sheets with up to four labelled pictures apiece, using the same sheet renderer as the planner. `see_page` gives the current library again and can start at any library number. If a view fills all 50 sheets, it tells the Producer which library number to request next. Sheets have stable keys based on their contents. Code rebuilds each request from the saved conversation and includes a sheet only with its newest answer in that request.

The newest page or library answer remains visible when the conversation folds. If the latest direct look has images, it keeps at least one image and takes any room left by the newest library. Up to 30 images from older answers can fill the remaining space, newest first. The whole request stays within the provider's 50-image limit. Answers whose images leave the context give the Producer the tool to call to see them again. The stored answers remain available.
