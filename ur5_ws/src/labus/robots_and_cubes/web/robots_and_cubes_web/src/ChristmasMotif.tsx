import christmasCopy from './christmas.json';
import type { VisualKind } from './types';

const silhouettes = Object.fromEntries(
  Object.entries(christmasCopy.motifs).map(([colour, { points }]) => [
    colour, `polygon(${points.map(([x, y]) => `${x}% ${y}%`).join(', ')})`,
  ]),
);

export function ChristmasMotif({ colour }: { colour: VisualKind }) {
  return <span className="christmas-motif" style={{ clipPath: silhouettes[colour] }} aria-hidden="true" />;
}
