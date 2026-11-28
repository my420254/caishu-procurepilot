"use client";

import { useState } from "react";
import { ShieldCheck, Check, X, Pencil } from "lucide-react";
import { InterruptData } from "@/lib/types";

interface Props {
  data: InterruptData;
  onApprove: () => void;
  onEdit?: (editedArgs: Record<string, unknown>, toolName: string) => void;
  onReject: (reason?: string) => void;
}

export default function ApprovalCard({ data, onApprove, onEdit, onReject }: Props) {
  const firstAction = Array.isArray(data.action_requests) && data.action_requests.length > 0
    ? data.action_requests[0]
    : undefined;
  const toolName = data.tool_name || firstAction?.name || "";
  const rawOrderData = firstAction?.args
    || data.tool_args
    || (Array.isArray(data.order_data) ? firstAction?.args : data.order_data)
    || {};
  const allowedDecisions = data.allowed_decisions || ["approve", "edit", "reject"];
  const canEdit = Boolean(onEdit && allowedDecisions.includes("edit"));

  const [editing, setEditing] = useState(false);
  const [editText, setEditText] = useState(() => JSON.stringify(rawOrderData, null, 2));
  const [editError, setEditError] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState("");

  const handleConfirmEdit = () => {
    try {
      const parsed = JSON.parse(editText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        setEditError("参数必须是 JSON 对象");
        return;
      }
      setEditError(null);
      onEdit?.(parsed as Record<string, unknown>, toolName);
    } catch (err) {
      setEditError(err instanceof Error ? err.message : "JSON 格式无效");
    }
  };

  return (
    <div className="mx-6 mb-3 animate-fade-in">
      <div className="max-w-3xl mx-auto border border-blue-200 bg-blue-50 rounded-xl p-4">
        <div className="flex items-center justify-between mb-3">
          <div className="flex items-center gap-2">
            <ShieldCheck size={16} className="text-blue-600" />
            <span className="text-sm font-medium text-blue-800">
              写前人工确认
            </span>
          </div>
          {canEdit && (
            <button
              type="button"
              onClick={() => {
                setEditing((v) => !v);
                setEditError(null);
              }}
              className="flex items-center gap-1 text-xs text-blue-700 hover:text-blue-900 px-2 py-1 rounded border border-blue-200 bg-white/80"
            >
              <Pencil size={12} />
              {editing ? "取消编辑" : "编辑参数"}
            </button>
          )}
        </div>

        <p className="text-xs text-blue-700 mb-3">
          以下高危写操作需要您的核对确认：
          {toolName && (
            <span className="font-mono font-medium ml-1 px-1.5 py-0.5 bg-blue-100 rounded">
              {toolName}
            </span>
          )}
        </p>

        {data.description && (
          <p className="text-xs text-gray-600 mb-3 whitespace-pre-wrap">{data.description}</p>
        )}

        {/* 参数详情 / 编辑框 */}
        {editing ? (
          <div className="mb-4">
            <textarea
              value={editText}
              onChange={(e) => setEditText(e.target.value)}
              rows={6}
              className="w-full p-3 text-xs font-mono bg-white rounded-lg border border-blue-200 focus:outline-none focus:ring-2 focus:ring-blue-400/30"
            />
            {editError && (
              <p className="text-xs text-red-600 mt-1">{editError}</p>
            )}
          </div>
        ) : (
          Object.keys(rawOrderData).length > 0 && (
            <div className="mb-4 p-3 bg-white/70 rounded-lg border border-blue-100">
              <table className="w-full text-xs">
                <tbody>
                  {Object.entries(rawOrderData).map(([key, value]) => (
                    <tr key={key} className="border-b border-blue-50 last:border-0">
                      <td className="py-1.5 pr-3 text-gray-500 font-medium whitespace-nowrap">
                        {key}
                      </td>
                      <td className="py-1.5 text-gray-800 break-all">
                        {typeof value === "object"
                          ? JSON.stringify(value)
                          : String(value)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        )}

        <div className="mb-3">
          <input
            type="text"
            value={rejectReason}
            onChange={(e) => setRejectReason(e.target.value)}
            placeholder="拒绝原因（可选，仅拒绝时附带）"
            className="w-full px-3 py-1.5 text-xs bg-white/80 border border-blue-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-400/30"
          />
        </div>

        {/* 审批按钮 */}
        <div className="flex gap-3">
          {editing ? (
            <button
              type="button"
              onClick={handleConfirmEdit}
              className="flex items-center gap-1.5 px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white text-sm font-medium rounded-lg transition-colors"
            >
              <Check size={14} />
              提交修改并执行
            </button>
          ) : (
            <button
              type="button"
              onClick={onApprove}
              className="flex items-center gap-1.5 px-4 py-2 bg-green-600 hover:bg-green-700 text-white text-sm font-medium rounded-lg transition-colors"
            >
              <Check size={14} />
              批准执行
            </button>
          )}
          <button
            type="button"
            onClick={() => onReject(rejectReason.trim() || undefined)}
            className="flex items-center gap-1.5 px-4 py-2 bg-red-500 hover:bg-red-600 text-white text-sm font-medium rounded-lg transition-colors"
          >
            <X size={14} />
            拒绝
          </button>
        </div>
      </div>
    </div>
  );
}
