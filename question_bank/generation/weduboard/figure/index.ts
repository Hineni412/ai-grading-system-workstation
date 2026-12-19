// AI 题图绘图描述语言的公共入口（前后端共用，无依赖）。
import { checkFigure, resolveFigure, type CheckContext, type FigureIssue, type Resolved } from './geometry.ts';
import { parseFigureSpec, type FigureSpec } from './spec.ts';

export * from './expr.ts';
export * from './spec.ts';
export * from './geometry.ts';

export interface FigureAnalysis {
  spec?: FigureSpec;
  resolved?: Resolved;
  /** 结构或几何错误：有错误的图不能被采用 */
  errors: string[];
  /** 一致性检查结果（记号与几何是否矛盾、题图数值是否来自题干） */
  issues: FigureIssue[];
}

/** 结构校验 → 求解点坐标 → 一致性检查。 */
export function analyzeFigure(raw: unknown, ctx: CheckContext): FigureAnalysis {
  const p = parseFigureSpec(raw);
  if (!p.spec) return { errors: p.errors, issues: [] };
  const resolved = resolveFigure(p.spec);
  if (resolved.errors.length) return { spec: p.spec, resolved, errors: resolved.errors.slice(0, 12), issues: [] };
  return { spec: p.spec, resolved, errors: [], issues: checkFigure(p.spec, resolved, ctx) };
}
