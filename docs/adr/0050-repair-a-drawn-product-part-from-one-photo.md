# Repair a drawn product part from one photo

Approved by Julian on Dec 18, 2026. [Spec #1875, fix 8](https://github.com/Julian-Win-Stack/adforge/issues/1875) · [Owner flow #1887](https://github.com/Julian-Win-Stack/adforge/issues/1887) · [Producer flow #1888](https://github.com/Julian-Win-Stack/adforge/issues/1888)

Sending several references can mix different sides of the product. In the Dec 18 tests, a
reference showing the right side and a short part name fixed five of five of the tested
pictures. The hand-picked inputs used earlier fixed none of five. The app picks one real
photo showing the part from the same side. In an owner's look check it considers the
photos attached to the filing's owner message first. The check after the repair sees
the same photo.

The Producer names the part and records what must be true of it. The app measures the
product and chooses the whole picture when it fills more of the frame or an enlarged
crop when it is small in the frame. The picture model puts the enlarged repair back into the shot and blends
it with the surrounding picture. Putting the crop back in code left a visible second
copy in earlier product-only redraws. The app checks the product dimensions before and
after repair and makes one more attempt when the size moves beyond the allowed margin.

Use a more exact drawing first when placement or use is wrong. The part repair works
on drawn products. Kept photos, pasted products and tiny products keep their existing
paths. If no photo shows the part, change the shot. If the repair still fails, change
the shot or use the available filming path. The failure counts toward the same two-flag
limit as any other drawing.
