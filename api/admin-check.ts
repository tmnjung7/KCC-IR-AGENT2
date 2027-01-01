import { checkAdminLogin } from "./_lib/ratelimit.js";

// 관리자 비밀번호 확인 — 비밀번호는 서버 환경변수(ADMIN_TOKEN)에만 있고 화면 코드에는 없다
export default async function handler(req: any, res: any) {
  if (req.method !== "POST") return res.status(405).json({ error: "Method not allowed" });
  const result = checkAdminLogin(req);
  return res.status(result.status).json(result.ok ? { ok: true } : { error: result.message });
}
