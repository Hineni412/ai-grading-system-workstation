// FigureSpec 的几何求解与一致性检查（纯计算，前后端共用）。
// - resolveFigure：按顺序求出每个点的平面坐标（斜二测投影立体坐标）；退化构造报错
// - checkFigure：图上记号与实际几何是否一致（直角记号、等长记号、平行记号、角度/长度标注），
//   以及题图上的数值是否出现在题干里（防止把答案或题干没有的条件画进学生版题图）
import { compileFn, evalConst } from './expr.ts';
import type { FigureSpec, ItemSpec, PointSpec } from './spec.ts';

export type Vec = { x: number; y: number };

export interface Resolved {
  pts: Map<string, Vec>;
  /** 由空间坐标投影得到的点（及依赖它们的点）：平面角度/长度不代表真实值，不做度量检查 */
  projected: Set<string>;
  errors: string[];
}

const sub = (a: Vec, b: Vec): Vec => ({ x: a.x - b.x, y: a.y - b.y });
const add = (a: Vec, b: Vec): Vec => ({ x: a.x + b.x, y: a.y + b.y });
const mul = (a: Vec, k: number): Vec => ({ x: a.x * k, y: a.y * k });
const dot = (a: Vec, b: Vec) => a.x * b.x + a.y * b.y;
const cross = (a: Vec, b: Vec) => a.x * b.y - a.y * b.x;
export const dist = (a: Vec, b: Vec) => Math.hypot(a.x - b.x, a.y - b.y);
const DEG = Math.PI / 180;

/** 斜二测：x 水平，y 轴与 x 轴成 45°、长度取一半，z 竖直 */
export function obliqueProject(x: number, y: number, z: number): Vec {
  return { x: x + y * 0.5 * Math.cos(45 * DEG), y: z + y * 0.5 * Math.sin(45 * DEG) };
}

function lineIntersect(a: Vec, b: Vec, c: Vec, d: Vec): Vec | null {
  const r = sub(b, a);
  const s = sub(d, c);
  const den = cross(r, s);
  if (Math.abs(den) < 1e-9 * Math.max(1, Math.hypot(r.x, r.y) * Math.hypot(s.x, s.y))) return null;
  const t = cross(sub(c, a), s) / den;
  return add(a, mul(r, t));
}

function foot(p: Vec, a: Vec, b: Vec): Vec {
  const d = sub(b, a);
  const t = dot(sub(p, a), d) / dot(d, d);
  return add(a, mul(d, t));
}

function triCenter(kind: string, A: Vec, B: Vec, C: Vec): Vec | null {
  if (Math.abs(cross(sub(B, A), sub(C, A))) < 1e-9) return null;
  switch (kind) {
    case 'centroid':
      return { x: (A.x + B.x + C.x) / 3, y: (A.y + B.y + C.y) / 3 };
    case 'incenter': {
      const a = dist(B, C);
      const b = dist(A, C);
      const c = dist(A, B);
      const s = a + b + c;
      return { x: (a * A.x + b * B.x + c * C.x) / s, y: (a * A.y + b * B.y + c * C.y) / s };
    }
    case 'circumcenter': {
      const d = 2 * (A.x * (B.y - C.y) + B.x * (C.y - A.y) + C.x * (A.y - B.y));
      const a2 = A.x ** 2 + A.y ** 2;
      const b2 = B.x ** 2 + B.y ** 2;
      const c2 = C.x ** 2 + C.y ** 2;
      return { x: (a2 * (B.y - C.y) + b2 * (C.y - A.y) + c2 * (A.y - B.y)) / d, y: (a2 * (C.x - B.x) + b2 * (A.x - C.x) + c2 * (B.x - A.x)) / d };
    }
    case 'orthocenter': {
      // 两条高的交点
      const fa = foot(A, B, C);
      const fb = foot(B, A, C);
      return lineIntersect(A, fa, B, fb);
    }
  }
  return null;
}

/** 点定义所依赖的点 */
export function pointDeps(p: PointSpec): string[] {
  if ('midpoint' in p) return p.midpoint;
  if ('along' in p) return p.along;
  if ('foot' in p) return [p.foot, ...p.line];
  if ('reflect' in p) return [p.reflect, ...p.line];
  if ('intersect' in p) return [...p.intersect[0], ...p.intersect[1]];
  if ('polar' in p) return [p.polar];
  if ('rotate' in p) return [p.rotate, p.center];
  if ('centerOf' in p) return p.of;
  return [];
}

export function resolveFigure(spec: FigureSpec): Resolved {
  const pts = new Map<string, Vec>();
  const projected = new Set<string>();
  const errors: string[] = [];
  for (const p of spec.points) {
    const g = (id: string) => pts.get(id)!;
    let v: Vec | null = null;
    try {
      if ('at' in p) v = { x: evalConst(p.at[0]), y: evalConst(p.at[1]) };
      else if ('at3' in p) {
        v = obliqueProject(evalConst(p.at3[0]), evalConst(p.at3[1]), evalConst(p.at3[2]));
        projected.add(p.id);
      } else if ('midpoint' in p) v = mul(add(g(p.midpoint[0]), g(p.midpoint[1])), 0.5);
      else if ('along' in p) v = add(g(p.along[0]), mul(sub(g(p.along[1]), g(p.along[0])), evalConst(p.t)));
      else if ('foot' in p) v = foot(g(p.foot), g(p.line[0]), g(p.line[1]));
      else if ('reflect' in p) v = sub(mul(foot(g(p.reflect), g(p.line[0]), g(p.line[1])), 2), g(p.reflect));
      else if ('intersect' in p) {
        const [[a, b], [c, d]] = p.intersect;
        v = lineIntersect(g(a), g(b), g(c), g(d));
        if (!v) errors.push(`点 ${p.id}：直线 ${a}${b} 与 ${c}${d} 平行或重合，没有唯一交点`);
      } else if ('polar' in p) {
        const L = evalConst(p.length);
        const t = evalConst(p.angle) * DEG;
        v = add(g(p.polar), { x: L * Math.cos(t), y: L * Math.sin(t) });
      } else if ('rotate' in p) {
        const t = evalConst(p.angle) * DEG;
        const c = g(p.center);
        const r = sub(g(p.rotate), c);
        v = add(c, { x: r.x * Math.cos(t) - r.y * Math.sin(t), y: r.x * Math.sin(t) + r.y * Math.cos(t) });
      } else if ('centerOf' in p) {
        v = triCenter(p.centerOf, g(p.of[0]), g(p.of[1]), g(p.of[2]));
        if (!v) errors.push(`点 ${p.id}：${p.of.join('')} 三点共线，无法求${p.centerOf}`);
      } else if ('onGraph' in p) {
        const x = evalConst(p.x);
        v = { x, y: compileFn(p.onGraph)(x) };
      }
    } catch (e) {
      errors.push(`点 ${p.id}：${(e as Error).message}`);
      v = null;
    }
    if (v && (!Number.isFinite(v.x) || !Number.isFinite(v.y))) {
      errors.push(`点 ${p.id}：坐标不是有限数`);
      v = null;
    }
    if ('line' in p && p.line && v) {
      const [a, b] = p.line;
      if (dist(g(a), g(b)) < 1e-9) errors.push(`点 ${p.id}：直线 ${a}${b} 的两点重合`);
    }
    // 求不出来时放在原点占位，避免级联报错（errors 已记录，图不会被采用）
    pts.set(p.id, v ?? { x: 0, y: 0 });
    if (pointDeps(p).some((d) => projected.has(d))) projected.add(p.id);
  }
  for (const it of spec.items) {
    if (it.type === 'circle' && it.radius !== undefined && !(evalConst(it.radius) > 0)) errors.push(`circle（圆心 ${it.center}）：半径必须为正数`);
    if (it.type === 'circle' && it.through && dist(pts.get(it.center)!, pts.get(it.through)!) < 1e-9) errors.push(`circle（圆心 ${it.center}）：经过的点与圆心重合`);
    if ((it.type === 'segment' || it.type === 'spring' || it.type === 'component' || it.type === 'surface') && dist(pts.get(it.from)!, pts.get(it.to)!) < 1e-9)
      errors.push(`${it.type} ${it.from}${it.to}：两端点重合（长度为 0）`);
    if (it.type === 'line' && dist(pts.get(it.through[0])!, pts.get(it.through[1])!) < 1e-9) errors.push(`line ${it.through.join('')}：两点重合`);
    if (it.type === 'angle') {
      const V = pts.get(it.vertex)!;
      if (dist(V, pts.get(it.from)!) < 1e-9 || dist(V, pts.get(it.to)!) < 1e-9) errors.push(`angle ∠${it.from}${it.vertex}${it.to}：边长为 0`);
    }
    if (it.type === 'function' || it.type === 'area') {
      const xs = it.domain ? [evalConst(it.domain[0]), evalConst(it.domain[1])] : spec.view ? [evalConst(spec.view.x[0]), evalConst(spec.view.x[1])] : [-5, 5];
      if (!(xs[0] < xs[1])) errors.push(`${it.type} ${it.expr}：定义域左端必须小于右端`);
      else {
        const f = compileFn(it.expr);
        let finite = 0;
        for (let i = 0; i <= 40; i++) if (Number.isFinite(f(xs[0] + ((xs[1] - xs[0]) * i) / 40))) finite++;
        if (finite < 2) errors.push(`${it.type} ${it.expr}：在定义域内几乎没有有效函数值`);
      }
    }
  }
  if ((spec.kind === 'geometry' || spec.kind === 'solid' || spec.kind === 'diagram') && spec.points.length) {
    // 所有点重合（全部在原点）多半是模型没算坐标
    const vs = [...pts.values()];
    const span = Math.max(...vs.map((v) => v.x)) - Math.min(...vs.map((v) => v.x)) + Math.max(...vs.map((v) => v.y)) - Math.min(...vs.map((v) => v.y));
    if (vs.length > 1 && span < 1e-6) errors.push('所有点都重合，请给出真实坐标');
  }
  return { pts, projected, errors };
}

// ---------------- 一致性检查 ----------------

export interface FigureIssue {
  /** strict：记号与几何明显矛盾（首次生成时反馈给模型修正）；info：提醒老师核对 */
  level: 'strict' | 'info';
  message: string;
}

function angleAt(V: Vec, A: Vec, B: Vec): number {
  const a = sub(A, V);
  const b = sub(B, V);
  const c = dot(a, b) / (Math.hypot(a.x, a.y) * Math.hypot(b.x, b.y));
  return Math.acos(Math.max(-1, Math.min(1, c))) / DEG;
}

/** 标注里的数值（「5」「3cm」「60°」「2√3」→ 5、3、60、2√3） */
export function labelNumbers(label: string): string[] {
  return label.match(/\d+(?:\.\d+)?(?:√\d+)?|√\d+/g) ?? [];
}

function parseLabelValue(label: string): number | null {
  const s = label.replace(/\s/g, '').replace(/^[A-Za-z∠]+\d*'*=/, '');
  let m = /^(\d+(?:\.\d+)?)?√(\d+(?:\.\d+)?)(?:cm|m|mm|km|°)?$/.exec(s);
  if (m) return (m[1] ? Number(m[1]) : 1) * Math.sqrt(Number(m[2]));
  m = /^(\d+(?:\.\d+)?)(?:cm|m|mm|km|°)?$/.exec(s);
  return m ? Number(m[1]) : null;
}

export interface CheckContext {
  /** 题图（stem）还是解析图（explanation） */
  target: 'stem' | 'explanation';
  /** 题干 + 选项文字：题图上出现的数值应能在这里找到 */
  givenText?: string;
}

export function checkFigure(spec: FigureSpec, r: Resolved, ctx: CheckContext): FigureIssue[] {
  const out: FigureIssue[] = [];
  const P = (id: string) => r.pts.get(id)!;
  const flat = (ids: string[]) => ids.some((id) => r.projected.has(id));

  // 直角记号 / 角度标注
  for (const it of spec.items) {
    if (it.type !== 'angle' || flat([it.vertex, it.from, it.to])) continue;
    const deg = angleAt(P(it.vertex), P(it.from), P(it.to));
    const name = `∠${it.from}${it.vertex}${it.to}`;
    if (it.right && Math.abs(deg - 90) > 1.5) out.push({ level: 'strict', message: `${name} 画了直角符号，但按坐标实际约为 ${deg.toFixed(1)}°` });
    const v = it.label && /°/.test(it.label) ? parseLabelValue(it.label) : null;
    if (v !== null && Math.abs(deg - v) > 3) out.push({ level: 'strict', message: `${name} 标注 ${it.label}，但按坐标实际约为 ${deg.toFixed(1)}°` });
  }

  // 等长记号 / 平行记号（同一组记号数的线段）
  const segs = spec.items.filter((it): it is Extract<ItemSpec, { type: 'segment' }> => it.type === 'segment');
  for (const n of [1, 2, 3]) {
    const g = segs.filter((s) => s.ticks === n && !flat([s.from, s.to]));
    if (g.length >= 2) {
      const ls = g.map((s) => dist(P(s.from), P(s.to)));
      const max = Math.max(...ls);
      const min = Math.min(...ls);
      if (max - min > 0.02 * max) out.push({ level: 'strict', message: `${g.map((s) => s.from + s.to).join('、')} 画了相同的等长记号（${n} 道），但按坐标长度不相等` });
    }
    const pg = segs.filter((s) => s.parallel === n && !flat([s.from, s.to]));
    for (let i = 1; i < pg.length; i++) {
      const a = sub(P(pg[0].to), P(pg[0].from));
      const b = sub(P(pg[i].to), P(pg[i].from));
      if (Math.abs(cross(a, b)) / (Math.hypot(a.x, a.y) * Math.hypot(b.x, b.y)) > Math.sin(1.5 * DEG))
        out.push({ level: 'strict', message: `${pg[0].from}${pg[0].to} 与 ${pg[i].from}${pg[i].to} 画了平行记号，但按坐标不平行` });
    }
  }

  // 长度标注之间的比例（只检查都标了数值的线段；示意图不必按比例时模型应省略数值以外的说明）
  const lens = segs
    .filter((s) => s.label && !flat([s.from, s.to]))
    .map((s) => ({ s, v: parseLabelValue(s.label!), L: dist(P(s.from), P(s.to)) }))
    .filter((x): x is { s: (typeof segs)[number]; v: number; L: number } => x.v !== null && x.v > 0);
  if (lens.length >= 2) {
    const ratios = lens.map((x) => x.L / x.v);
    const max = Math.max(...ratios);
    const min = Math.min(...ratios);
    if (max > min * 1.15)
      out.push({ level: 'info', message: `线段长度标注（${lens.map((x) => `${x.s.from}${x.s.to}=${x.s.label}`).join('，')}）与图上比例不一致（未按比例绘制）` });
  }

  // 题图上的数值必须来自题干（防止泄露答案或添加题干没有的条件）
  if (ctx.target === 'stem' && ctx.givenText !== undefined) {
    const given = new Set(labelNumbers(ctx.givenText.replace(/\\sqrt\{(\d+)\}/g, '√$1').replace(/\\circ/g, '°')));
    const labels: string[] = [];
    for (const p of spec.points) if (p.label) labels.push(p.label);
    for (const it of spec.items) if ('label' in it && it.label) labels.push(it.label);
    for (const it of spec.items) if (it.type === 'text') labels.push(it.text);
    const stray = new Set<string>();
    for (const l of labels) for (const n of labelNumbers(l.replace(/_\{?\d+\}?/g, ''))) if (!given.has(n)) stray.add(n);
    if (stray.size)
      out.push({ level: 'info', message: `题图上的数值 ${[...stray].join('、')} 没有出现在题干/选项中：可能泄露答案，或是题干没有给出的条件，请核对` });
  }
  return out;
}

/** 已求解点的包围盒 */
export function figureBounds(r: Resolved): { minX: number; minY: number; maxX: number; maxY: number } | null {
  const vs = [...r.pts.values()];
  if (!vs.length) return null;
  return { minX: Math.min(...vs.map((v) => v.x)), minY: Math.min(...vs.map((v) => v.y)), maxX: Math.max(...vs.map((v) => v.x)), maxY: Math.max(...vs.map((v) => v.y)) };
}
