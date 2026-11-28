"use client";

import { useState } from "react";
import { login } from "@/lib/api";
import { UserIdentity } from "@/lib/types";

interface Props {
  open: boolean;
  canClose: boolean;
  onClose: () => void;
  onSuccess: (user: UserIdentity) => void;
}

const DEMO_ACCOUNTS = [
  { username: "buyer_zhang", password: "buyer123", label: "采购员", badge: "bg-blue-50 text-blue-700 border-blue-200" },
  { username: "approver_chen", password: "approver123", label: "审批主管", badge: "bg-purple-50 text-purple-700 border-purple-200" },
  { username: "warehouse_li", password: "warehouse123", label: "库管员", badge: "bg-amber-50 text-amber-700 border-amber-200" },
  { username: "admin", password: "admin123", label: "管理员", badge: "bg-emerald-50 text-emerald-700 border-emerald-200" },
];

export default function LoginModal({ open, canClose, onClose, onSuccess }: Props) {
  const [username, setUsername] = useState("buyer_zhang");
  const [password, setPassword] = useState("buyer123");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  if (!open) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const data = await login(username, password);
      onSuccess(data.user);
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-xs">
      <div className="bg-white rounded-2xl shadow-xl border border-gray-100 w-full max-w-md p-6">
        <div className="flex items-center justify-between mb-4">
          <div>
            <h2 className="text-lg font-bold text-gray-900">登录采枢 CaiShu 采购工作台</h2>
            <p className="text-xs text-gray-500 mt-0.5">对接企业 ERP 统一认证（当前：金蝶/用友仿真靶机 erp-go），登录后继承 RBAC 工具与技能权限</p>
          </div>
          {canClose && (
            <button onClick={onClose} className="text-gray-400 hover:text-gray-600 text-sm px-2 py-1">
              关闭
            </button>
          )}
        </div>

        <div className="mb-4">
          <div className="text-xs font-medium text-gray-500 mb-2">测试账号快捷填入（真实校验密码并签发 HS256 JWT）：</div>
          <div className="grid grid-cols-2 gap-2">
            {DEMO_ACCOUNTS.map((acc) => (
              <button
                key={acc.username}
                type="button"
                onClick={() => {
                  setUsername(acc.username);
                  setPassword(acc.password);
                  setError("");
                }}
                className={`text-left px-3 py-2 rounded-lg border text-xs transition hover:opacity-90 ${acc.badge} ${
                  username === acc.username ? "ring-2 ring-offset-1 ring-blue-500" : ""
                }`}
              >
                <div className="font-semibold">{acc.label}</div>
                <div className="opacity-80 truncate">{acc.username}</div>
              </button>
            ))}
          </div>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3">
          <div>
            <label className="block text-xs font-medium text-gray-700 mb-1">用户名</label>
            <input
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="w-full px-3 py-2 text-sm border border-gray-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500"
              required
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-gray-700 mb-1">密码</label>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full px-3 py-2 text-sm border border-gray-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500"
              required
            />
          </div>
          {error && <div className="text-xs text-red-600 bg-red-50 px-3 py-2 rounded-lg">{error}</div>}
          <button
            type="submit"
            disabled={loading}
            className="w-full py-2.5 bg-blue-600 hover:bg-blue-700 disabled:bg-blue-300 text-white text-sm font-medium rounded-lg transition"
          >
            {loading ? "登录签发 Token 中..." : "登录并加载角色权限"}
          </button>
        </form>
      </div>
    </div>
  );
}
