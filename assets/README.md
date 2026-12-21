# Diagram assets

`architecture.drawio` is the editable source, built with the official AWS icon
stencil. Its labels are in English and emoji-free. The README references a rendered
`architecture.png`, which is not committed yet and needs to be exported once.

## Export the rendered diagram

With the draw.io desktop app:

1. Open `architecture.drawio`.
2. File, then Export as, then PNG.
3. Set zoom to 200% and enable a transparent background.
4. Save as `architecture.png` in this folder.

An SVG export also works, and is what some AWS samples commit. If you prefer SVG,
save it as `architecture.svg` and update the image reference in the README.

Keep the `.drawio` source in sync whenever the architecture changes, then
re-export. The source is what reviewers edit; the exported image is what renders
on GitHub.
