// Original 48-unit pieces with two-tone engraving and a consistent base.
const base = '<path d="M10 37Q8 38 7 42H41Q40 38 38 37Z"/>';
const band = '<path d="M12 33Q9 34 10 37H38Q39 34 36 33Z"/>';
const shapes = {
  p: '<path d="M13 35Q20 29 20 23Q15 21 17 18L19 17A7.3 7.3 0 1 1 29 17L31 18Q33 21 28 23Q28 29 35 35Z"/><path d="M13 34Q10 35 10 38H38Q38 35 35 34Z"/><path d="M19 22H29" class="etch"/>',
  r: '<path d="M13 34L16 29V17L10 13V5H16V9H21V5H27V9H32V5H38V13L32 17V29L35 34Z"/><path d="M11 13H37M16 17H32M16 29H32" class="etch"/>'+band,
  b: '<path d="M12 34Q19 29 18 26C6 20 19 12 24 6C29 12 42 20 30 26Q29 29 36 34Z"/><circle cx="24" cy="6" r="2.7"/><path d="M29 12L23 19M17 25H31M18 29H30" class="etch"/>'+band,
  n: '<path d="M12 35Q14 28 23 23L25 18L19 21L13 26Q9 27 6 22L13 12L18 9L17 4L23 7L27 4L28 8Q41 12 37 35Z"/><path d="M28 9Q36 17 31 32M7 22L10 22" class="etch"/><circle fill="var(--edge)" stroke="none" cx="17" cy="14" r="1.65"/>'+band,
  q: '<path d="M13 33L6 12L16 21L14 8L21 19L24 5L27 19L34 8L32 21L42 12L35 33Z"/><path d="M12 28Q24 24 36 28M13 32Q24 29 35 32" class="etch"/>'+[[6,12],[14,8],[24,5],[34,8],[42,12]].map(([x,y])=>'<circle cx="'+x+'" cy="'+y+'" r="2.5"/>').join('')+band,
  k: '<path d="M24 3V13M20 6H28" stroke-width="3"/><path d="M14 34L13 28C-1 14 14 10 20 16C18 9 30 9 28 16C34 10 49 14 35 28L34 34Z"/><path d="M20 16L24 25L28 16M13 28Q24 24 35 28M14 32Q24 28 34 32" class="etch"/>'+band,
};
export const names = {p:'pawn', r:'rook', n:'knight', b:'bishop', q:'queen', k:'king'};
export function piece(type, color) {
  return '<svg aria-hidden="true" viewBox="0 0 48 48" class="piece '+color+'" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'+shapes[type]+base+'</svg>';
}
