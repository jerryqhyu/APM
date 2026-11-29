// Liquid Glass's refraction: the content behind a glass control bends near its edges, as through a
// lens. It is an SVG filter applied to the backdrop (`backdrop-filter: url(#apm-glass)`), which only
// Chromium draws; elsewhere the glass is clear and blurred without bending (see styles.css).
//
// The filter displaces what is behind by a map stretched over the element: neutral (0.5) in the
// middle, rising to 1 at the left and top edges and falling to 0 at the right and bottom, so each
// edge shows what is a little further in. `band` is how far in from each edge the bending reaches.

const NS = "http://www.w3.org/2000/svg";

function gradient(axis: "x" | "y", band: number, channel: "ff0000" | "00ff00"): string {
  const full = `#${channel}`;
  const half = `#${channel.replace("ff", "80")}`;
  const end = axis === "x" ? `x2="1" y2="0"` : `x2="0" y2="1"`;
  const svg =
    `<svg xmlns="${NS}" width="100" height="100" preserveAspectRatio="none">` +
    `<linearGradient id="g" ${end}>` +
    `<stop offset="0" stop-color="${full}"/>` +
    `<stop offset="${band}" stop-color="${half}"/>` +
    `<stop offset="${1 - band}" stop-color="${half}"/>` +
    `<stop offset="1" stop-color="#000000"/>` +
    `</linearGradient><rect width="100" height="100" fill="url(#g)"/></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

function lens(id: string, bandX: number, bandY: number, scale: number): string {
  const image = (href: string, result: string) =>
    `<feImage x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="${result}" href="${href}"/>`;
  return (
    `<filter id="${id}" x="0" y="0" width="100%" height="100%" color-interpolation-filters="sRGB">` +
    image(gradient("x", bandX, "ff0000"), "dx") +
    image(gradient("y", bandY, "00ff00"), "dy") +
    `<feComposite in="dx" in2="dy" operator="arithmetic" k2="1" k3="1" result="map"/>` +
    `<feDisplacementMap in="SourceGraphic" in2="map" scale="${scale}" xChannelSelector="R" yChannelSelector="G"/>` +
    `</filter>`
  );
}

/** Adds the lens filters to the page, and marks it `refract` where the browser draws them. */
export function installGlass(): void {
  const chromium = (navigator as Navigator & { userAgentData?: { brands?: { brand: string }[] } }).userAgentData?.brands?.some(
    (b) => b.brand === "Chromium",
  );
  if (!chromium) return;
  const holder = document.createElementNS(NS, "svg");
  holder.setAttribute("aria-hidden", "true");
  holder.setAttribute("width", "0");
  holder.setAttribute("height", "0");
  holder.style.position = "absolute";
  // Small controls bend over a wide part of their width; large surfaces only along their edges.
  holder.innerHTML = lens("apm-glass", 0.2, 0.32, 22) + lens("apm-glass-wide", 0.05, 0.1, 30);
  document.body.prepend(holder);
  document.documentElement.classList.add("refract");
}
