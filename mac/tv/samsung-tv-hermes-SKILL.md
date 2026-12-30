---
name: samsung-tv
description: Control the living-room Samsung TV, native streaming apps, and the idle photo wall from Hermes.
---
The living-room Mac mini at 192.168.1.113 drives the Samsung TV over HDMI. Use the living-room-tv tools. Do not SSH to the Mac.

- Check the room with tv_status. List wall photos with tv_photos.
- Turn the TV on or off with tv_power.
- Open Netflix, Prime, Disney+, YouTube, or Apple TV with tv_open. Do not open those sites in Chrome.
- After a TV app is open, move with tv_press and click with tv_click. x and y are percentages of the screen, 0 to 100.
- Type a search with tv_type. Inside Netflix, Prime, and Disney+ the Mac cannot see the TV picture.
- Put the Mac picture back with tv_hdmi. Show or hide the photo wall with tv_wallpaper. Show or hide the Handsfree overlay with tv_overlay.
- The phone remote is http://192.168.1.113:8792/tv. If a phone cannot open it, tell them to join the living-room Wi-Fi.
