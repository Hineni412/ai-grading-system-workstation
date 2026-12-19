// AI 题图的绘图描述语言（FigureSpec）：一份受约束的 JSON 场景描述。
// 模型只能输出这里列出的图元；没有任何代码执行能力（表达式由 expr.ts 白名单解析）。
// parseFigureSpec 做结构校验 + 规范化（丢弃未知字段、限制数量与长度），前后端共用。
import { evalConst, ExprError, parseExpr } from './expr.ts';

export const FIGURE_SPEC_VERSION = 1;

export type Num = number | string;
export const DIRS = ['auto', 'N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'] as const;
export type Dir = (typeof DIRS)[number];
export const LINE_STYLES = ['solid', 'dashed', 'dotted'] as const;
export type LineStyle = (typeof LINE_STYLES)[number];
export const COLORS = ['black', 'gray', 'blue', 'red'] as const;
export type Color = (typeof COLORS)[number];
export const FILLS = ['none', 'light', 'gray', 'hatch'] as const;
export type Fill = (typeof FILLS)[number];
export const FIGURE_KINDS = ['geometry', 'coordinate', 'solid', 'numberline', 'chart', 'diagram'] as const;
export type FigureKind = (typeof FIGURE_KINDS)[number];
export const COMPONENTS = ['resistor', 'rheostat', 'battery', 'lamp', 'switch', 'ammeter', 'voltmeter', 'galvanometer', 'capacitor', 'motor', 'bell', 'fuse', 'diode', 'inductor', 'acSource'] as const;
/** 化学常见实验装置（at = 底部中点；size = 高度，世界单位） */
export const APPARATUS = ['testTube', 'beaker', 'flask', 'conicalFlask', 'alcoholLamp', 'gasJar', 'trough', 'funnel', 'separatoryFunnel', 'longNeckFunnel', 'stand', 'uTube'] as const;
export type ApparatusKind = (typeof APPARATUS)[number];
export const ATOM_ID_RE = /^[a-z][a-z0-9]{0,3}$/;
const ELEMENT_RE = /^[A-Z][a-z]?$/;
export type ComponentKind = (typeof COMPONENTS)[number];
export const CENTERS = ['centroid', 'circumcenter', 'incenter', 'orthocenter'] as const;

type Pair = [string, string];

/** 点：一种定义方式 + 显示选项。定义只能引用「前面」已定义的点（杜绝循环）。 */
export type PointDef =
  | { at: [Num, Num] }
  /** 立体图：空间坐标 [x, y, z]，按斜二测画法投影（x 水平、y 斜 45° 取半、z 竖直） */
  | { at3: [Num, Num, Num] }
  | { midpoint: Pair }
  /** A + t·(B − A) */
  | { along: Pair; t: Num }
  /** 点到直线的垂足 */
  | { foot: string; line: Pair }
  /** 关于直线的对称点 */
  | { reflect: string; line: Pair }
  /** 两直线交点 */
  | { intersect: [Pair, Pair] }
  /** 从某点出发，长度 length，方向角 angle（度，逆时针，0° 指向右） */
  | { polar: string; length: Num; angle: Num }
  /** 绕 center 逆时针旋转 angle 度 */
  | { rotate: string; center: string; angle: Num }
  | { centerOf: (typeof CENTERS)[number]; of: [string, string, string] }
  /** 函数图象上横坐标为 x 的点 */
  | { onGraph: string; x: Num };

export type PointSpec = PointDef & { id: string; label?: string; pos?: Dir; dot?: 'solid' | 'hollow' | 'none' };

interface Stroke {
  style?: LineStyle;
  color?: Color;
  weight?: 'thin' | 'normal' | 'bold';
}

export type ItemSpec =
  | ({ type: 'segment'; from: string; to: string; arrow?: 'none' | 'end' | 'start' | 'both'; label?: string; labelPos?: 'auto' | 'left' | 'right'; ticks?: number; parallel?: number } & Stroke)
  | ({ type: 'line'; through: Pair; label?: string } & Stroke)
  | ({ type: 'ray'; from: string; through: string; label?: string } & Stroke)
  | ({ type: 'polygon'; points: string[]; fill?: Fill } & Stroke)
  | ({ type: 'polyline'; points: (string | [Num, Num])[]; smooth?: boolean; arrow?: 'none' | 'end' } & Stroke)
  | ({ type: 'circle'; center: string; radius?: Num; through?: string; fill?: Fill } & Stroke)
  /** 以 center 为圆心、从 from 逆时针画到 to 的圆弧（半径 = |center−from|） */
  | ({ type: 'arc'; center: string; from: string; to: string } & Stroke)
  /** 角标记：顶点 vertex，从射线 vertex→from 转到 vertex→to 的（较小）角。right=true 画直角符号 */
  | { type: 'angle'; vertex: string; from: string; to: string; arcs?: number; right?: boolean; label?: string; color?: Color }
  | ({ type: 'function'; expr: string; domain?: [Num, Num]; label?: string; labelAt?: Num } & Stroke)
  /** 两条函数曲线之间（默认与 x 轴之间）的阴影区域 */
  | { type: 'area'; expr: string; expr2?: string; domain: [Num, Num]; fill?: Fill }
  | { type: 'text'; at: string | [Num, Num]; text: string; size?: 'small' | 'normal' | 'large'; pos?: Dir; color?: Color }
  /** 矩形（物理中的木块等）：左下角 at，宽 w、高 h，绕左下角逆时针转 angle 度 */
  | ({ type: 'rect'; at: [Num, Num] | string; w: Num; h: Num; angle?: Num; label?: string; fill?: Fill } & Stroke)
  /** 地面/墙面：线段 from→to，沿前进方向右侧画短斜线 */
  | { type: 'surface'; from: string; to: string; side?: 'left' | 'right' }
  | { type: 'spring'; from: string; to: string; coils?: number; label?: string }
  /** 电路元件：画在 from→to 这段导线的中间 */
  | { type: 'component'; kind: ComponentKind; from: string; to: string; label?: string }
  /** 力：作用点 at，方向角 angle（度，逆时针，0° 向右），长度 length（世界单位，默认 1.5），标注如 F、G、F_N、f */
  | ({ type: 'force'; at: string; angle: Num; length?: Num; label?: string } & Stroke)
  /** 滑轮：圆心、半径；mount = top 画出顶部的固定挂架（定滑轮） */
  | { type: 'pulley'; center: string; radius: Num; mount?: 'top' | 'none'; label?: string }
  /** 透镜：光心 at，高度 height（竖直放置）；convex 凸透镜（两端向外箭头）/ concave 凹透镜 */
  | { type: 'lens'; at: string; height: Num; kind: 'convex' | 'concave'; label?: string }
  /** 化学实验装置：at = 底部中点，size = 高度，liquid = 液面高度占比 0–1 */
  | { type: 'apparatus'; kind: ApparatusKind; at: string | [Num, Num]; size?: Num; liquid?: number; label?: string }
  /** 结构式 / 键线式：原子坐标以键长为单位（scale 为键长，默认 1）；skeletal = true 时碳原子不标符号 */
  | {
      type: 'molecule';
      at: string | [Num, Num];
      scale?: Num;
      skeletal?: boolean;
      atoms: { id: string; x: number; y: number; el?: string; label?: string; charge?: string }[];
      bonds: { from: string; to: string; order?: 1 | 2 | 3 }[];
    };

export interface AxisSpec {
  label?: string;
  step?: Num;
  /** 是否标注刻度数值（默认 true） */
  numbers?: boolean;
}

export interface NumberLineSpec {
  min: Num;
  max: Num;
  step?: Num;
  /** 每隔几个刻度标数值（默认 1） */
  labelEvery?: number;
  points?: { value: Num; label?: string; hollow?: boolean }[];
  /** 解集等区间；from/to 省略表示向该方向无限延伸 */
  ranges?: { from?: Num; to?: Num; fromOpen?: boolean; toOpen?: boolean }[];
}

export interface ChartSpec {
  type: 'bar' | 'line' | 'pie';
  categories: string[];
  series: { name: string; values: number[] }[];
  xLabel?: string;
  yLabel?: string;
  yMax?: number;
  yStep?: number;
  /** 在柱顶/折点/扇形上标数值 */
  valueLabels?: boolean;
}

export interface FigureSpec {
  version: 1;
  kind: FigureKind;
  points: PointSpec[];
  items: ItemSpec[];
  /** coordinate：可视范围 { x: [min,max], y: [min,max] } */
  view?: { x: [Num, Num]; y: [Num, Num] };
  axes?: { x?: AxisSpec; y?: AxisSpec; grid?: boolean; origin?: boolean };
  /** 坐标图默认等比例；函数图象可设 false */
  equalScale?: boolean;
  numberLine?: NumberLineSpec;
  chart?: ChartSpec;
  /** 图下方的图名，如「图1」（可选） */
  caption?: string;
}

export const LIMITS = {
  points: 40,
  items: 80,
  label: 24,
  text: 40,
  caption: 20,
  polyPoints: 40,
  categories: 16,
  series: 4,
  nlPoints: 12,
  nlRanges: 4,
  atoms: 30,
  bonds: 40,
  json: 16000,
};

export const POINT_ID_RE = /^[A-Za-z][A-Za-z0-9]{0,3}'{0,2}$/;

export interface ParseResult {
  spec?: FigureSpec;
  errors: string[];
}

const isObj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);

/**
 * 结构校验 + 规范化：未知字段被丢弃，枚举/数量/长度受限，常量表达式必须能求值，点只能引用前面的点。
 * 返回的 errors 是给模型修复用的中文说明（同时也是前端丢弃脏数据的依据）。
 */
export function parseFigureSpec(raw: unknown): ParseResult {
  const errors: string[] = [];
  const err = (path: string, msg: string) => {
    if (errors.length < 24) errors.push(`${path}：${msg}`);
  };
  if (!isObj(raw)) return { errors: ['spec 必须是对象'] };
  try {
    if (JSON.stringify(raw).length > LIMITS.json) return { errors: [`spec 过大（>${LIMITS.json} 字符），请精简图元`] };
  } catch {
    return { errors: ['spec 无法序列化'] };
  }

  const str = (path: string, v: unknown, max: number, required = false): string | undefined => {
    if (v === undefined || v === null || v === '') {
      if (required) err(path, '必填');
      return undefined;
    }
    if (typeof v !== 'string') return void err(path, '应为字符串');
    const s = v.replace(/[\u0000-\u001f\u007f<>]/g, '').trim();
    if (s.length > max) return void err(path, `过长（≤${max} 字）`);
    return s || undefined;
  };
  const num = (path: string, v: unknown, required = true): Num | undefined => {
    if (v === undefined || v === null) {
      if (required) err(path, '必填');
      return undefined;
    }
    try {
      evalConst(v);
      return v as Num;
    } catch (e) {
      err(path, e instanceof ExprError ? e.message : '应为数字或常量表达式');
      return undefined;
    }
  };
  const en = <T extends string>(path: string, v: unknown, allowed: readonly T[]): T | undefined => {
    if (v === undefined || v === null) return undefined;
    if (typeof v === 'string' && (allowed as readonly string[]).includes(v)) return v as T;
    err(path, `只能是 ${allowed.join(' | ')}`);
    return undefined;
  };
  const int = (path: string, v: unknown, min: number, max: number): number | undefined => {
    if (v === undefined || v === null) return undefined;
    if (typeof v !== 'number' || !Number.isInteger(v) || v < min || v > max) return void err(path, `应为 ${min}–${max} 的整数`);
    return v;
  };
  const bool = (v: unknown) => (typeof v === 'boolean' ? v : undefined);
  const exprStr = (path: string, v: unknown): string | undefined => {
    if (typeof v !== 'string' || !v.trim()) return void err(path, '应为含 x 的表达式字符串');
    try {
      parseExpr(v, ['x']);
      return v.trim();
    } catch (e) {
      return void err(path, (e as Error).message);
    }
  };
  const tuple = (path: string, v: unknown, n: number): Num[] | undefined => {
    if (!Array.isArray(v) || v.length !== n) return void err(path, `应为长度 ${n} 的数组`);
    const out = v.map((x, i) => num(`${path}[${i}]`, x));
    return out.every((x) => x !== undefined) ? (out as Num[]) : undefined;
  };

  const kind = en('kind', raw.kind, FIGURE_KINDS);
  if (!kind) err('kind', `必填，取 ${FIGURE_KINDS.join(' | ')}`);

  // ---------- 点 ----------
  const defined = new Set<string>();
  const ref = (path: string, v: unknown): string | undefined => {
    if (typeof v !== 'string') return void err(path, '应为点名');
    if (!defined.has(v)) return void err(path, `点「${v}」未定义（只能引用在它之前定义的点）`);
    return v;
  };
  const pair = (path: string, v: unknown): Pair | undefined => {
    if (!Array.isArray(v) || v.length !== 2) return void err(path, '应为两个点名 [A, B]');
    const a = ref(`${path}[0]`, v[0]);
    const b = ref(`${path}[1]`, v[1]);
    if (a && b && a === b) return void err(path, '两个点不能相同');
    return a && b ? [a, b] : undefined;
  };

  const points: PointSpec[] = [];
  const rawPoints = raw.points === undefined ? [] : raw.points;
  if (!Array.isArray(rawPoints)) err('points', '应为数组');
  else if (rawPoints.length > LIMITS.points) err('points', `最多 ${LIMITS.points} 个点`);
  else
    rawPoints.forEach((rp, i) => {
      const path = `points[${i}]`;
      if (!isObj(rp)) return err(path, '应为对象');
      const id = rp.id;
      if (typeof id !== 'string' || !POINT_ID_RE.test(id)) return err(`${path}.id`, '点名应为字母开头、≤4 个字母数字，可带 \' （如 A、B1、P\'）');
      if (defined.has(id)) return err(`${path}.id`, `点「${id}」重复定义`);
      let def: PointDef | undefined;
      const n0 = errors.length;
      if ('at' in rp) {
        const t = tuple(`${path}.at`, rp.at, 2);
        if (t) def = { at: t as [Num, Num] };
      } else if ('at3' in rp) {
        const t = tuple(`${path}.at3`, rp.at3, 3);
        if (t) def = { at3: t as [Num, Num, Num] };
      } else if ('midpoint' in rp) {
        const p = pair(`${path}.midpoint`, rp.midpoint);
        if (p) def = { midpoint: p };
      } else if ('along' in rp) {
        const p = pair(`${path}.along`, rp.along);
        const t = num(`${path}.t`, rp.t);
        if (p && t !== undefined) def = { along: p, t };
      } else if ('foot' in rp) {
        const a = ref(`${path}.foot`, rp.foot);
        const l = pair(`${path}.line`, rp.line);
        if (a && l) def = { foot: a, line: l };
      } else if ('reflect' in rp) {
        const a = ref(`${path}.reflect`, rp.reflect);
        const l = pair(`${path}.line`, rp.line);
        if (a && l) def = { reflect: a, line: l };
      } else if ('intersect' in rp) {
        const v = rp.intersect;
        if (!Array.isArray(v) || v.length !== 2) err(`${path}.intersect`, '应为两条直线 [[A,B],[C,D]]');
        else {
          const l1 = pair(`${path}.intersect[0]`, v[0]);
          const l2 = pair(`${path}.intersect[1]`, v[1]);
          if (l1 && l2) def = { intersect: [l1, l2] };
        }
      } else if ('polar' in rp) {
        const a = ref(`${path}.polar`, rp.polar);
        const len = num(`${path}.length`, rp.length);
        const ang = num(`${path}.angle`, rp.angle);
        if (a && len !== undefined && ang !== undefined) def = { polar: a, length: len, angle: ang };
      } else if ('rotate' in rp) {
        const a = ref(`${path}.rotate`, rp.rotate);
        const c = ref(`${path}.center`, rp.center);
        const ang = num(`${path}.angle`, rp.angle);
        if (a && c && ang !== undefined) def = { rotate: a, center: c, angle: ang };
      } else if ('centerOf' in rp) {
        const k = en(`${path}.centerOf`, rp.centerOf, CENTERS);
        const of = rp.of;
        if (!Array.isArray(of) || of.length !== 3) err(`${path}.of`, '应为三个点名');
        else {
          const ids = of.map((x, j) => ref(`${path}.of[${j}]`, x));
          if (k && ids.every(Boolean)) def = { centerOf: k, of: ids as [string, string, string] };
        }
      } else if ('onGraph' in rp) {
        const e = exprStr(`${path}.onGraph`, rp.onGraph);
        const x = num(`${path}.x`, rp.x);
        if (e && x !== undefined) def = { onGraph: e, x };
      } else err(path, '缺少定义方式（at / at3 / midpoint / along / foot / reflect / intersect / polar / rotate / centerOf / onGraph 之一）');
      if (!def || errors.length > n0) return;
      const p: PointSpec = { id, ...def };
      const label = rp.label === '' ? '' : str(`${path}.label`, rp.label, LIMITS.label);
      if (label !== undefined) p.label = label;
      const pos = en(`${path}.pos`, rp.pos, DIRS);
      if (pos) p.pos = pos;
      const dot = en(`${path}.dot`, rp.dot, ['solid', 'hollow', 'none'] as const);
      if (dot) p.dot = dot;
      points.push(p);
      defined.add(id);
    });

  // ---------- 图元 ----------
  const stroke = (path: string, o: Record<string, unknown>): Stroke => {
    const s: Stroke = {};
    const st = en(`${path}.style`, o.style, LINE_STYLES);
    if (st) s.style = st;
    const c = en(`${path}.color`, o.color, COLORS);
    if (c) s.color = c;
    const w = en(`${path}.weight`, o.weight, ['thin', 'normal', 'bold'] as const);
    if (w) s.weight = w;
    return s;
  };
  const opt = <T extends object>(o: T, k: string, v: unknown): T => (v === undefined ? o : ({ ...o, [k]: v } as T));

  const items: ItemSpec[] = [];
  const rawItems = raw.items === undefined ? [] : raw.items;
  if (!Array.isArray(rawItems)) err('items', '应为数组');
  else if (rawItems.length > LIMITS.items) err('items', `最多 ${LIMITS.items} 个图元`);
  else
    rawItems.forEach((ri, i) => {
      const path = `items[${i}]`;
      if (!isObj(ri)) return err(path, '应为对象');
      const n0 = errors.length;
      let it: ItemSpec | undefined;
      const label = (k = 'label') => str(`${path}.${k}`, ri[k], LIMITS.label);
      switch (ri.type) {
        case 'segment': {
          const a = ref(`${path}.from`, ri.from);
          const b = ref(`${path}.to`, ri.to);
          if (a && b && a === b) err(path, '起点与终点相同');
          it = { type: 'segment', from: a!, to: b!, ...stroke(path, ri) };
          it = opt(it, 'arrow', en(`${path}.arrow`, ri.arrow, ['none', 'end', 'start', 'both'] as const));
          it = opt(it, 'label', label());
          it = opt(it, 'labelPos', en(`${path}.labelPos`, ri.labelPos, ['auto', 'left', 'right'] as const));
          it = opt(it, 'ticks', int(`${path}.ticks`, ri.ticks, 0, 3));
          it = opt(it, 'parallel', int(`${path}.parallel`, ri.parallel, 0, 3));
          break;
        }
        case 'line': {
          const p = pair(`${path}.through`, ri.through);
          it = opt<ItemSpec>({ type: 'line', through: p!, ...stroke(path, ri) }, 'label', label());
          break;
        }
        case 'ray': {
          const a = ref(`${path}.from`, ri.from);
          const b = ref(`${path}.through`, ri.through);
          if (a && b && a === b) err(path, '起点与经过点相同');
          it = opt<ItemSpec>({ type: 'ray', from: a!, through: b!, ...stroke(path, ri) }, 'label', label());
          break;
        }
        case 'polygon': {
          const ps = ri.points;
          if (!Array.isArray(ps) || ps.length < 3 || ps.length > LIMITS.polyPoints) err(`${path}.points`, `应为 3–${LIMITS.polyPoints} 个点名`);
          else {
            const ids = ps.map((x, j) => ref(`${path}.points[${j}]`, x));
            it = { type: 'polygon', points: ids as string[], ...stroke(path, ri) };
            it = opt(it, 'fill', en(`${path}.fill`, ri.fill, FILLS));
          }
          break;
        }
        case 'polyline': {
          const ps = ri.points;
          if (!Array.isArray(ps) || ps.length < 2 || ps.length > LIMITS.polyPoints) err(`${path}.points`, `应为 2–${LIMITS.polyPoints} 个点（点名或 [x,y]）`);
          else {
            const pts = ps.map((x, j) => (typeof x === 'string' ? ref(`${path}.points[${j}]`, x) : tuple(`${path}.points[${j}]`, x, 2)));
            it = { type: 'polyline', points: pts as (string | [Num, Num])[], ...stroke(path, ri) };
            it = opt(it, 'smooth', bool(ri.smooth));
            it = opt(it, 'arrow', en(`${path}.arrow`, ri.arrow, ['none', 'end'] as const));
          }
          break;
        }
        case 'circle': {
          const c = ref(`${path}.center`, ri.center);
          const hasR = ri.radius !== undefined;
          const hasT = ri.through !== undefined;
          if (hasR === hasT) err(path, 'radius 与 through 必须且只能给一个');
          it = { type: 'circle', center: c!, ...stroke(path, ri) };
          if (hasR) it = opt(it, 'radius', num(`${path}.radius`, ri.radius));
          if (hasT) it = opt(it, 'through', ref(`${path}.through`, ri.through));
          it = opt(it, 'fill', en(`${path}.fill`, ri.fill, FILLS));
          break;
        }
        case 'arc': {
          it = { type: 'arc', center: ref(`${path}.center`, ri.center)!, from: ref(`${path}.from`, ri.from)!, to: ref(`${path}.to`, ri.to)!, ...stroke(path, ri) };
          break;
        }
        case 'angle': {
          const v = ref(`${path}.vertex`, ri.vertex);
          const a = ref(`${path}.from`, ri.from);
          const b = ref(`${path}.to`, ri.to);
          if (v && (v === a || v === b)) err(path, 'from/to 不能与 vertex 相同');
          it = { type: 'angle', vertex: v!, from: a!, to: b! };
          it = opt(it, 'arcs', int(`${path}.arcs`, ri.arcs, 1, 3));
          it = opt(it, 'right', bool(ri.right));
          it = opt(it, 'label', label());
          it = opt(it, 'color', en(`${path}.color`, ri.color, COLORS));
          break;
        }
        case 'function': {
          const e = exprStr(`${path}.expr`, ri.expr);
          it = { type: 'function', expr: e!, ...stroke(path, ri) };
          if (ri.domain !== undefined) it = opt(it, 'domain', tuple(`${path}.domain`, ri.domain, 2));
          it = opt(it, 'label', label());
          if (ri.labelAt !== undefined) it = opt(it, 'labelAt', num(`${path}.labelAt`, ri.labelAt));
          break;
        }
        case 'area': {
          const e = exprStr(`${path}.expr`, ri.expr);
          it = { type: 'area', expr: e!, domain: tuple(`${path}.domain`, ri.domain, 2) as [Num, Num] };
          if (ri.expr2 !== undefined) it = opt(it, 'expr2', exprStr(`${path}.expr2`, ri.expr2));
          it = opt(it, 'fill', en(`${path}.fill`, ri.fill, FILLS));
          break;
        }
        case 'text': {
          const at = typeof ri.at === 'string' ? ref(`${path}.at`, ri.at) : tuple(`${path}.at`, ri.at, 2);
          const text = str(`${path}.text`, ri.text, LIMITS.text, true);
          it = { type: 'text', at: at as string | [Num, Num], text: text! };
          it = opt(it, 'size', en(`${path}.size`, ri.size, ['small', 'normal', 'large'] as const));
          it = opt(it, 'pos', en(`${path}.pos`, ri.pos, DIRS));
          it = opt(it, 'color', en(`${path}.color`, ri.color, COLORS));
          break;
        }
        case 'rect': {
          const at = typeof ri.at === 'string' ? ref(`${path}.at`, ri.at) : tuple(`${path}.at`, ri.at, 2);
          it = { type: 'rect', at: at as [Num, Num] | string, w: num(`${path}.w`, ri.w)!, h: num(`${path}.h`, ri.h)!, ...stroke(path, ri) };
          if (ri.angle !== undefined) it = opt(it, 'angle', num(`${path}.angle`, ri.angle));
          it = opt(it, 'label', label());
          it = opt(it, 'fill', en(`${path}.fill`, ri.fill, FILLS));
          break;
        }
        case 'surface': {
          it = { type: 'surface', from: ref(`${path}.from`, ri.from)!, to: ref(`${path}.to`, ri.to)! };
          it = opt(it, 'side', en(`${path}.side`, ri.side, ['left', 'right'] as const));
          break;
        }
        case 'spring': {
          it = { type: 'spring', from: ref(`${path}.from`, ri.from)!, to: ref(`${path}.to`, ri.to)! };
          it = opt(it, 'coils', int(`${path}.coils`, ri.coils, 3, 20));
          it = opt(it, 'label', label());
          break;
        }
        case 'component': {
          const k = en(`${path}.kind`, ri.kind, COMPONENTS);
          if (!k) err(`${path}.kind`, `必填，取 ${COMPONENTS.join(' | ')}`);
          it = { type: 'component', kind: k!, from: ref(`${path}.from`, ri.from)!, to: ref(`${path}.to`, ri.to)! };
          it = opt(it, 'label', label());
          break;
        }
        case 'force': {
          it = { type: 'force', at: ref(`${path}.at`, ri.at)!, angle: num(`${path}.angle`, ri.angle)!, ...stroke(path, ri) };
          if (ri.length !== undefined) {
            const l = num(`${path}.length`, ri.length);
            if (l !== undefined && !(evalConst(l) > 0)) err(`${path}.length`, '应为正数');
            else it = opt(it, 'length', l);
          }
          it = opt(it, 'label', label());
          break;
        }
        case 'pulley': {
          const r = num(`${path}.radius`, ri.radius);
          if (r !== undefined && !(evalConst(r) > 0)) err(`${path}.radius`, '应为正数');
          it = { type: 'pulley', center: ref(`${path}.center`, ri.center)!, radius: r! };
          it = opt(it, 'mount', en(`${path}.mount`, ri.mount, ['top', 'none'] as const));
          it = opt(it, 'label', label());
          break;
        }
        case 'lens': {
          const h = num(`${path}.height`, ri.height);
          if (h !== undefined && !(evalConst(h) > 0)) err(`${path}.height`, '应为正数');
          const k = en(`${path}.kind`, ri.kind, ['convex', 'concave'] as const);
          if (!k) err(`${path}.kind`, '必填，取 convex | concave');
          it = { type: 'lens', at: ref(`${path}.at`, ri.at)!, height: h!, kind: k! };
          it = opt(it, 'label', label());
          break;
        }
        case 'apparatus': {
          const k = en(`${path}.kind`, ri.kind, APPARATUS);
          if (!k) err(`${path}.kind`, `必填，取 ${APPARATUS.join(' | ')}`);
          const at = typeof ri.at === 'string' ? ref(`${path}.at`, ri.at) : tuple(`${path}.at`, ri.at, 2);
          it = { type: 'apparatus', kind: k!, at: at as string | [Num, Num] };
          if (ri.size !== undefined) {
            const z = num(`${path}.size`, ri.size);
            if (z !== undefined && !(evalConst(z) > 0)) err(`${path}.size`, '应为正数');
            else it = opt(it, 'size', z);
          }
          if (ri.liquid !== undefined) {
            if (typeof ri.liquid !== 'number' || !(ri.liquid >= 0 && ri.liquid <= 1)) err(`${path}.liquid`, '应为 0–1 的数（液面高度占比）');
            else it = opt(it, 'liquid', ri.liquid);
          }
          it = opt(it, 'label', label());
          break;
        }
        case 'molecule': {
          const at = typeof ri.at === 'string' ? ref(`${path}.at`, ri.at) : tuple(`${path}.at`, ri.at, 2);
          const atoms: Extract<ItemSpec, { type: 'molecule' }>['atoms'] = [];
          const ids = new Set<string>();
          if (!Array.isArray(ri.atoms) || ri.atoms.length < 1 || ri.atoms.length > LIMITS.atoms) err(`${path}.atoms`, `应为 1–${LIMITS.atoms} 个原子`);
          else
            ri.atoms.forEach((a, j) => {
              const ap = `${path}.atoms[${j}]`;
              if (!isObj(a)) return err(ap, '应为对象');
              if (typeof a.id !== 'string' || !ATOM_ID_RE.test(a.id)) return err(`${ap}.id`, '原子 id 为小写字母开头、≤4 个字母数字（如 a1、c2）');
              if (ids.has(a.id)) return err(`${ap}.id`, `原子「${a.id}」重复`);
              if (typeof a.x !== 'number' || typeof a.y !== 'number' || !Number.isFinite(a.x) || !Number.isFinite(a.y) || Math.abs(a.x) > 50 || Math.abs(a.y) > 50) return err(ap, 'x、y 应为 −50…50 的数（以键长为单位）');
              let o: (typeof atoms)[number] = { id: a.id, x: a.x, y: a.y };
              if (a.el !== undefined) {
                if (typeof a.el !== 'string' || !ELEMENT_RE.test(a.el)) return err(`${ap}.el`, '元素符号首字母大写（如 C、O、Cl）');
                o.el = a.el;
              }
              o = opt(o, 'label', str(`${ap}.label`, a.label, 8));
              o = opt(o, 'charge', en(`${ap}.charge`, a.charge, ['+', '-', '2+', '2-', '3+', '3-'] as const));
              ids.add(a.id);
              atoms.push(o);
            });
          const bonds: Extract<ItemSpec, { type: 'molecule' }>['bonds'] = [];
          if (!Array.isArray(ri.bonds) || ri.bonds.length > LIMITS.bonds) err(`${path}.bonds`, `应为数组（≤${LIMITS.bonds}）`);
          else
            ri.bonds.forEach((b, j) => {
              const bp = `${path}.bonds[${j}]`;
              if (!isObj(b)) return err(bp, '应为对象');
              if (typeof b.from !== 'string' || !ids.has(b.from) || typeof b.to !== 'string' || !ids.has(b.to)) return err(bp, 'from/to 必须是已定义的原子 id');
              if (b.from === b.to) return err(bp, '不能连到自身');
              const ord = b.order === undefined ? undefined : int(`${bp}.order`, b.order, 1, 3);
              bonds.push(ord && ord > 1 ? { from: b.from, to: b.to, order: ord as 2 | 3 } : { from: b.from, to: b.to });
            });
          it = { type: 'molecule', at: at as string | [Num, Num], atoms, bonds };
          if (ri.scale !== undefined) {
            const z = num(`${path}.scale`, ri.scale);
            if (z !== undefined && !(evalConst(z) > 0)) err(`${path}.scale`, '应为正数');
            else it = opt(it, 'scale', z);
          }
          it = opt(it, 'skeletal', bool(ri.skeletal));
          break;
        }
        default:
          err(`${path}.type`, '未知图元类型（segment/line/ray/polygon/polyline/circle/arc/angle/function/area/text/rect/surface/spring/component/force/pulley/lens/apparatus/molecule）');
      }
      if (it && errors.length === n0) items.push(it);
    });

  const spec: FigureSpec = { version: 1, kind: kind ?? 'geometry', points, items };

  if (raw.view !== undefined) {
    const v = raw.view;
    if (!isObj(v)) err('view', '应为 { x: [min,max], y: [min,max] }');
    else {
      const x = tuple('view.x', v.x, 2);
      const y = tuple('view.y', v.y, 2);
      if (x && y) {
        if (evalConst(x[0]) >= evalConst(x[1]) || evalConst(y[0]) >= evalConst(y[1])) err('view', 'min 必须小于 max');
        else spec.view = { x: x as [Num, Num], y: y as [Num, Num] };
      }
    }
  }
  if (raw.axes !== undefined) {
    const a = raw.axes;
    if (!isObj(a)) err('axes', '应为对象');
    else {
      const axis = (k: 'x' | 'y'): AxisSpec | undefined => {
        const o = a[k];
        if (o === undefined) return undefined;
        if (!isObj(o)) return void err(`axes.${k}`, '应为对象');
        let s: AxisSpec = {};
        s = opt(s, 'label', str(`axes.${k}.label`, o.label, 8));
        if (o.step !== undefined) {
          const st = num(`axes.${k}.step`, o.step);
          if (st !== undefined && evalConst(st) <= 0) err(`axes.${k}.step`, '应为正数');
          else s = opt(s, 'step', st);
        }
        s = opt(s, 'numbers', bool(o.numbers));
        return s;
      };
      let ax: NonNullable<FigureSpec['axes']> = {};
      ax = opt(ax, 'x', axis('x'));
      ax = opt(ax, 'y', axis('y'));
      ax = opt(ax, 'grid', bool(a.grid));
      ax = opt(ax, 'origin', bool(a.origin));
      spec.axes = ax;
    }
  }
  if (typeof raw.equalScale === 'boolean') spec.equalScale = raw.equalScale;
  const cap = str('caption', raw.caption, LIMITS.caption);
  if (cap) spec.caption = cap;

  if (raw.numberLine !== undefined) {
    const n = raw.numberLine;
    if (!isObj(n)) err('numberLine', '应为对象');
    else {
      const min = num('numberLine.min', n.min);
      const max = num('numberLine.max', n.max);
      let nl: NumberLineSpec = { min: min!, max: max! };
      if (min !== undefined && max !== undefined && evalConst(min) >= evalConst(max)) err('numberLine', 'min 必须小于 max');
      if (n.step !== undefined) {
        const st = num('numberLine.step', n.step);
        if (st !== undefined && min !== undefined && max !== undefined) {
          const sv = evalConst(st);
          if (sv <= 0 || (evalConst(max) - evalConst(min)) / sv > 60) err('numberLine.step', '应为正数，且刻度不超过 60 个');
          else nl = opt(nl, 'step', st);
        }
      }
      nl = opt(nl, 'labelEvery', int('numberLine.labelEvery', n.labelEvery, 1, 10));
      if (n.points !== undefined) {
        if (!Array.isArray(n.points) || n.points.length > LIMITS.nlPoints) err('numberLine.points', `应为数组（≤${LIMITS.nlPoints}）`);
        else
          nl.points = n.points.flatMap((p, j) => {
            if (!isObj(p)) return (err(`numberLine.points[${j}]`, '应为对象'), []);
            const value = num(`numberLine.points[${j}].value`, p.value);
            if (value === undefined) return [];
            let o: NonNullable<NumberLineSpec['points']>[number] = { value };
            o = opt(o, 'label', str(`numberLine.points[${j}].label`, p.label, LIMITS.label));
            o = opt(o, 'hollow', bool(p.hollow));
            return [o];
          });
      }
      if (n.ranges !== undefined) {
        if (!Array.isArray(n.ranges) || n.ranges.length > LIMITS.nlRanges) err('numberLine.ranges', `应为数组（≤${LIMITS.nlRanges}）`);
        else
          nl.ranges = n.ranges.flatMap((r, j) => {
            if (!isObj(r)) return (err(`numberLine.ranges[${j}]`, '应为对象'), []);
            if (r.from === undefined && r.to === undefined) return (err(`numberLine.ranges[${j}]`, 'from 与 to 至少给一个'), []);
            let o: NonNullable<NumberLineSpec['ranges']>[number] = {};
            o = opt(o, 'from', num(`numberLine.ranges[${j}].from`, r.from, false));
            o = opt(o, 'to', num(`numberLine.ranges[${j}].to`, r.to, false));
            o = opt(o, 'fromOpen', bool(r.fromOpen));
            o = opt(o, 'toOpen', bool(r.toOpen));
            return [o];
          });
      }
      spec.numberLine = nl;
    }
  }

  if (raw.chart !== undefined) {
    const c = raw.chart;
    if (!isObj(c)) err('chart', '应为对象');
    else {
      const type = en('chart.type', c.type, ['bar', 'line', 'pie'] as const);
      if (!type) err('chart.type', '必填，取 bar | line | pie');
      const cats = Array.isArray(c.categories) ? c.categories.map((x, j) => str(`chart.categories[${j}]`, x, 12, true) ?? '') : (err('chart.categories', '应为字符串数组'), []);
      if (cats.length < 1 || cats.length > LIMITS.categories) err('chart.categories', `应有 1–${LIMITS.categories} 个类别`);
      const series: ChartSpec['series'] = [];
      if (!Array.isArray(c.series) || c.series.length < 1 || c.series.length > LIMITS.series) err('chart.series', `应有 1–${LIMITS.series} 组数据`);
      else
        c.series.forEach((s, j) => {
          if (!isObj(s)) return err(`chart.series[${j}]`, '应为对象');
          const name = str(`chart.series[${j}].name`, s.name, 12) ?? '';
          const vals = s.values;
          if (!Array.isArray(vals) || vals.length !== cats.length || !vals.every((v) => typeof v === 'number' && Number.isFinite(v) && v >= 0))
            return err(`chart.series[${j}].values`, `应为 ${cats.length} 个非负数（与 categories 一一对应）`);
          series.push({ name, values: vals as number[] });
        });
      if (type === 'pie' && series.length !== 1) err('chart.series', '扇形图只能有 1 组数据');
      if (type === 'pie' && series[0] && !(series[0].values.reduce((a, b) => a + b, 0) > 0)) err('chart.series', '扇形图数据之和必须大于 0');
      let ch: ChartSpec = { type: type ?? 'bar', categories: cats, series };
      ch = opt(ch, 'xLabel', str('chart.xLabel', c.xLabel, 12));
      ch = opt(ch, 'yLabel', str('chart.yLabel', c.yLabel, 12));
      if (typeof c.yMax === 'number' && c.yMax > 0) ch.yMax = c.yMax;
      if (typeof c.yStep === 'number' && c.yStep > 0) ch.yStep = c.yStep;
      ch = opt(ch, 'valueLabels', bool(c.valueLabels));
      spec.chart = ch;
    }
  }

  // 种类与内容的对应
  if (spec.kind === 'numberline' && !spec.numberLine) err('numberLine', 'kind 为 numberline 时必填');
  if (spec.kind === 'chart' && !spec.chart) err('chart', 'kind 为 chart 时必填');
  if (spec.kind !== 'numberline' && spec.kind !== 'chart' && !spec.items.length && !errors.length) err('items', '至少需要一个图元');
  if (spec.kind === 'coordinate' && !spec.view && !errors.length) err('view', 'kind 为 coordinate 时必须给出可视范围 view');

  return errors.length ? { errors } : { spec, errors };
}
