"""Low-frequency pose guide for a local one-person opening. No identity or wardrobe texture."""


def render(pen, layout, width, height):
    # All offsets in units of standing height. Leave headroom and lead space in the gaze direction.
    size, side = layout["size"], layout.get("side")
    unit = height * {"medium": 1.72, "medium_close": 2.52, "close": 4.65}[size]
    origin = width * (.39 if side else .5)
    top = height * .078
    pitch, hands = layout.get("pitch"), layout.get("hands")
    tilt = {"up": -.016, "down": .018}.get(pitch, 0)
    profile = bool(side)

    def point(x, y):
        return origin + x * unit, top + y * unit

    def fill(tone, *points):
        pen.polygon([point(x, y) for x, y in points], fill=tone)

    def oval(cx, cy, rx, ry, tone):
        pen.ellipse((point(cx-rx, cy-ry), point(cx+rx, cy+ry)), fill=tone)

    # Shoulders, neck and a separate face plane. A solid dark oval leaves a grey face in img2img.
    shoulder = .088 if profile else .118
    fill(152, (-.027,.135), (-shoulder,.171), (-.087,.39), (-.091,.57),
         (.087,.57), (shoulder,.171), (.027,.135))
    fill(180, (-.022,.078), (-.027,.142), (0,.179), (.027,.142), (.021,.081))
    cx = .009 if profile else 0
    oval(cx, .059 + tilt * .5, .052, .062, 85)
    if profile:
        # Right profile, flipped at export for a left eyeline.
        fill(204, (cx-.01,.061), (cx+.043,.044+tilt), (cx+.048,.074+tilt),
             (cx+.058,.088+tilt), (cx+.048,.091+tilt), (cx+.037,.128+tilt),
             (cx-.009,.108+tilt))
        oval(cx+.035, .073+tilt, .007, .0035, 96)
    else:
        jaw = .134 + tilt
        brow = .052 + 1.6 * tilt
        fill(206, (-.043,brow), (.043,brow), (.036,jaw-.028), (0,jaw), (-.036,jaw-.028))
        for sign in (-1, 1):
            oval(sign*.022, brow + .023, .010, .0035, 104)
        fill(173, (0,brow+.026), (-.004,jaw-.032), (.004,jaw-.032))
    # Keep an authored close-up on the face, never zoom out to include the hands.
    if size == "close":
        return
    reach, level = {"held": (.032,.32), "spread": (.075,.263),
                    "chest": (.031,.227)}.get(hands, (.127,.54))
    prop = layout.get("paper")
    palms = []
    for sign in (-1, 1):
        ex = sign * (shoulder + .008)
        px, py = sign * reach, level
        if prop == "opening":
            px, py = sign * .054, level - (.05 if sign == 1 else 0)
        if profile:
            px += .056
        pen.line([point(sign*(shoulder-.017), .19), point(ex,.343), point(px,py)],
                 width=max(1, round(.044*unit)), fill=137, joint="curve")
        palms.append((px, py))
    # Put an open flap / paper in the gap, under the hands. Do not add props to a generic grasp.
    if prop:
        x = sum(px for px, _ in palms) / 2
        y = level
        if prop == "opening":
            fill(212, (x-.063,y-.032), (x,y-.082), (x+.063,y-.032))
            fill(241, (x-.061,y-.032), (x+.061,y-.032), (x+.061,y+.04), (x-.061,y+.04))
            fill(218, (x-.061,y-.03), (x,y+.01), (x+.061,y-.03))
        elif prop == "sheet":
            fill(238, (x-.071,y-.062), (x+.071,y-.062), (x+.071,y+.062), (x-.071,y+.062))
    for px, py in palms:
        oval(px, py, .016, .023, 190)
