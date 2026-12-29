"use strict";

const horseArtReady = Promise.all(
  Array.from(document.querySelectorAll(".horse-sprite"), (sprite) => sprite.decode().catch(() => {}))
);

const paintTrinkets = (() => {
  // Hook coordinates are percentages of each sprite, along the tinsel and cloth.
  const doorHooks = [
    [75, 26], [22, 38], [77, 40], [27, 23], [17, 49], [71, 17], [76, 59], [24, 57],
    [38, 15], [87, 32], [16, 30], [66, 62], [84, 49], [31, 62], [87, 56], [16, 58]
  ];
  const insideHooks = [
    [32, 28], [87, 63], [26, 30], [89, 40], [28, 22], [79, 78], [91, 51], [23, 47],
    [26, 50], [88, 75], [35, 19], [58, 82], [42, 26], [92, 58], [74, 83], [86, 69]
  ];

  return (container, ids, inside, freshIndex) => {
    const hooks = inside ? insideHooks : doorHooks;
    const byOrnament = new Map();
    const pieces = ids.map((id, index) => {
      if (!byOrnament.has(id)) byOrnament.set(id, {slot: byOrnament.size, copies: 0});
      const hook = byOrnament.get(id);
      const [x, y] = hooks[hook.slot % hooks.length];
      const copy = hook.copies++;
      const offset = inside ? Math.min(2.4, copy * 1.3) : Math.min(4, copy * 2.2);
      const direction = copy % 2 ? 1 : -1;
      const size = Math.max(.55, 1 - copy * .13);
      const piece = document.createElement("span");
      piece.className = "trinket";
      piece.dataset.ornament = id;
      piece.style.left = `${x + direction * offset}%`;
      piece.style.top = `${y + offset * .55}%`;
      piece.style.width = `${(inside ? 9 : 13) * size}%`;
      piece.style.height = `${(inside ? 7.5 : 8.7) * size}%`;
      piece.style.rotate = `${(x < 50 ? -13 : 15) + direction * offset * 5}deg`;
      piece.classList.toggle("fresh", index === freshIndex);
      return piece;
    });
    container.replaceChildren(...pieces);
  };
})();
