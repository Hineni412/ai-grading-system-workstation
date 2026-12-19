// 安全的数学表达式：自写的词法 + 递归下降解析 → AST → 求值。
// 绝不使用 eval / new Function；只认白名单里的常量、函数与变量 x。
// 前后端共用（无依赖、无 Node/DOM API）。

export type Expr =
  | { k: 'num'; v: number }
  | { k: 'var'; name: string }
  | { k: 'neg'; a: Expr }
  | { k: 'bin'; op: '+' | '-' | '*' | '/' | '^'; a: Expr; b: Expr }
  | { k: 'call'; fn: string; args: Expr[] };

export const EXPR_MAX_LEN = 160;
const MAX_NODES = 200;

const CONSTS: Record<string, number> = { pi: Math.PI, π: Math.PI, e: Math.E };

const rad = (d: number) => (d * Math.PI) / 180;
const FUNCS: Record<string, { n: number; f: (...a: number[]) => number }> = {
  sin: { n: 1, f: Math.sin },
  cos: { n: 1, f: Math.cos },
  tan: { n: 1, f: Math.tan },
  asin: { n: 1, f: Math.asin },
  acos: { n: 1, f: Math.acos },
  atan: { n: 1, f: Math.atan },
  sind: { n: 1, f: (d) => Math.sin(rad(d)) },
  cosd: { n: 1, f: (d) => Math.cos(rad(d)) },
  tand: { n: 1, f: (d) => Math.tan(rad(d)) },
  sqrt: { n: 1, f: Math.sqrt },
  cbrt: { n: 1, f: Math.cbrt },
  abs: { n: 1, f: Math.abs },
  ln: { n: 1, f: Math.log },
  log: { n: 1, f: Math.log10 },
  log2: { n: 1, f: Math.log2 },
  exp: { n: 1, f: Math.exp },
  floor: { n: 1, f: Math.floor },
  ceil: { n: 1, f: Math.ceil },
  round: { n: 1, f: Math.round },
  sign: { n: 1, f: Math.sign },
  min: { n: 2, f: Math.min },
  max: { n: 2, f: Math.max },
};

export class ExprError extends Error {}

type Tok = { t: 'num'; v: number } | { t: 'id'; v: string } | { t: 'op'; v: string };

function lex(src: string): Tok[] {
  const out: Tok[] = [];
  let i = 0;
  while (i < src.length) {
    const c = src[i];
    if (/\s/.test(c)) {
      i++;
      continue;
    }
    if (/[0-9.]/.test(c)) {
      const m = /^(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?/.exec(src.slice(i));
      if (!m) throw new ExprError(`无法识别的数字（位置 ${i + 1}）`);
      out.push({ t: 'num', v: Number(m[0]) });
      i += m[0].length;
      continue;
    }
    if (/[A-Za-zπ]/.test(c)) {
      const m = /^(π|[A-Za-z][A-Za-z0-9]*)/.exec(src.slice(i))!;
      out.push({ t: 'id', v: m[0] });
      i += m[0].length;
      continue;
    }
    if (c === '*' && src[i + 1] === '*') {
      out.push({ t: 'op', v: '^' });
      i += 2;
      continue;
    }
    if ('+-*/^(),'.includes(c)) {
      out.push({ t: 'op', v: c });
      i++;
      continue;
    }
    if (c === '×' || c === '·') {
      out.push({ t: 'op', v: '*' });
      i++;
      continue;
    }
    if (c === '−') {
      out.push({ t: 'op', v: '-' });
      i++;
      continue;
    }
    throw new ExprError(`表达式中有不允许的字符「${c}」`);
  }
  return out;
}

/**
 * 解析表达式。vars：允许出现的变量名（函数图象用 ['x']，常量表达式用 []）。
 * 支持 + - * / ^（右结合）、一元负号、括号、白名单函数、隐式乘法（2x、2(x+1)、(x+1)(x-1)、2sqrt(3)）。
 */
export function parseExpr(src: string, vars: readonly string[] = []): Expr {
  if (typeof src !== 'string') throw new ExprError('表达式必须是字符串');
  if (src.length > EXPR_MAX_LEN) throw new ExprError(`表达式过长（>${EXPR_MAX_LEN} 字符）`);
  const toks = lex(src);
  if (!toks.length) throw new ExprError('表达式为空');
  let p = 0;
  let nodes = 0;
  const node = <T extends Expr>(e: T): T => {
    if (++nodes > MAX_NODES) throw new ExprError('表达式过于复杂');
    return e;
  };
  const peek = () => toks[p];
  const isOp = (v: string) => peek()?.t === 'op' && peek()!.v === v;

  function expr(depth: number): Expr {
    if (depth > 40) throw new ExprError('表达式嵌套过深');
    let a = term(depth);
    while (isOp('+') || isOp('-')) {
      const op = toks[p++].v as '+' | '-';
      a = node({ k: 'bin', op, a, b: term(depth) });
    }
    return a;
  }
  function startsFactor(): boolean {
    const t = peek();
    return !!t && (t.t === 'num' || t.t === 'id' || (t.t === 'op' && t.v === '('));
  }
  function term(depth: number): Expr {
    let a = unary(depth);
    for (;;) {
      if (isOp('*') || isOp('/')) {
        const op = toks[p++].v as '*' | '/';
        a = node({ k: 'bin', op, a, b: unary(depth) });
      } else if (startsFactor()) {
        // 隐式乘法：2x、2(x+1)、(x+1)(x-1)、2pi
        a = node({ k: 'bin', op: '*', a, b: power(depth) });
      } else return a;
    }
  }
  function unary(depth: number): Expr {
    if (isOp('-')) {
      p++;
      return node({ k: 'neg', a: unary(depth + 1) });
    }
    if (isOp('+')) {
      p++;
      return unary(depth + 1);
    }
    return power(depth);
  }
  function power(depth: number): Expr {
    const base = atom(depth);
    if (isOp('^')) {
      p++;
      return node({ k: 'bin', op: '^', a: base, b: unary(depth + 1) });
    }
    return base;
  }
  function atom(depth: number): Expr {
    const t = toks[p++];
    if (!t) throw new ExprError('表达式不完整');
    if (t.t === 'num') return node({ k: 'num', v: t.v });
    if (t.t === 'id') {
      const name = t.v;
      if (FUNCS[name]) {
        if (!isOp('(')) throw new ExprError(`函数 ${name} 后面需要括号`);
        p++;
        const args: Expr[] = [expr(depth + 1)];
        while (isOp(',')) {
          p++;
          args.push(expr(depth + 1));
        }
        if (!isOp(')')) throw new ExprError('缺少右括号');
        p++;
        if (args.length !== FUNCS[name].n) throw new ExprError(`函数 ${name} 需要 ${FUNCS[name].n} 个参数`);
        return node({ k: 'call', fn: name, args });
      }
      if (name in CONSTS) return node({ k: 'num', v: CONSTS[name] });
      if (vars.includes(name)) return node({ k: 'var', name });
      throw new ExprError(`未知的名称「${name}」（只允许 ${[...vars, 'pi', 'e'].join('、')} 与白名单函数）`);
    }
    if (t.v === '(') {
      const e = expr(depth + 1);
      if (!isOp(')')) throw new ExprError('缺少右括号');
      p++;
      return e;
    }
    throw new ExprError(`意外的符号「${t.v}」`);
  }

  const e = expr(0);
  if (p < toks.length) throw new ExprError(`多余的内容「${toks[p].v}」`);
  return e;
}

export function evalExpr(e: Expr, env: Record<string, number> = {}): number {
  switch (e.k) {
    case 'num':
      return e.v;
    case 'var':
      return env[e.name] ?? NaN;
    case 'neg':
      return -evalExpr(e.a, env);
    case 'call':
      return FUNCS[e.fn].f(...e.args.map((a) => evalExpr(a, env)));
    case 'bin': {
      const a = evalExpr(e.a, env);
      const b = evalExpr(e.b, env);
      switch (e.op) {
        case '+':
          return a + b;
        case '-':
          return a - b;
        case '*':
          return a * b;
        case '/':
          return a / b;
        case '^':
          // 负底数的奇数分母分数次幂（如 x^(1/3)）按实数立方根理解
          if (a < 0 && !Number.isInteger(b)) {
            const inv = 1 / b;
            if (Number.isInteger(Math.round(inv)) && Math.abs(inv - Math.round(inv)) < 1e-9 && Math.round(inv) % 2 !== 0) return -Math.pow(-a, b);
          }
          return Math.pow(a, b);
      }
    }
  }
}

/** 常量：数字或常量表达式字符串（如 "sqrt(3)"、"2*cosd(30)"）。 */
export function evalConst(v: unknown): number {
  if (typeof v === 'number') {
    if (!Number.isFinite(v)) throw new ExprError('数值必须是有限数');
    return v;
  }
  if (typeof v === 'string') {
    const n = evalExpr(parseExpr(v, []));
    if (!Number.isFinite(n)) throw new ExprError(`「${v}」的值不是有限数`);
    return n;
  }
  throw new ExprError('应为数字或常量表达式字符串');
}

/** 编译单变量函数 f(x)。 */
export function compileFn(src: string): (x: number) => number {
  const e = parseExpr(src, ['x']);
  return (x: number) => evalExpr(e, { x });
}
