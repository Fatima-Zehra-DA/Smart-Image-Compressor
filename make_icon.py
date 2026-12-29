from PIL import Image

img = Image.open("app_icon.png").convert("RGBA")

img.save(
    "app.ico",
    format="ICO",
    sizes=[
        (16, 16),
        (24, 24),
        (32, 32),
        (48, 48),
        (64, 64),
        (128, 128),
        (256, 256)
    ]
)

print("Application icon created successfully!")