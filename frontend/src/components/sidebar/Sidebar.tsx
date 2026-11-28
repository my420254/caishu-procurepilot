"use client";

import { Conversation, RoleType, UserIdentity } from "@/lib/types";
import Logo from "./Logo";
import NewChatButton from "./NewChatButton";
import SearchBox from "./SearchBox";
import HistoryList from "./HistoryList";

const ROLE_BADGES: Record<RoleType, { text: string; cls: string }> = {
  buyer: { text: "采购员", cls: "bg-blue-100 text-blue-700" },
  approver: { text: "审批主管", cls: "bg-purple-100 text-purple-700" },
  warehouse: { text: "库管员", cls: "bg-amber-100 text-amber-700" },
  admin: { text: "管理员", cls: "bg-emerald-100 text-emerald-700" },
};

interface Props {
  conversations: Conversation[];
  activeThreadId: string;
  searchQuery: string;
  user: UserIdentity | null;
  onSearchChange: (v: string) => void;
  onNewChat: () => void;
  onSelectThread: (id: string) => void;
  onDeleteThread: (id: string) => void;
  onSwitchAccount: () => void;
  onLogout: () => void;
}

export default function Sidebar({
  conversations,
  activeThreadId,
  searchQuery,
  user,
  onSearchChange,
  onNewChat,
  onSelectThread,
  onDeleteThread,
  onSwitchAccount,
  onLogout,
}: Props) {
  const badge = user ? ROLE_BADGES[user.role] : null;

  return (
    <aside className="w-[280px] h-screen flex flex-col bg-[#F9FAFB] border-r border-gray-200 shrink-0">
      <Logo />
      <NewChatButton onClick={onNewChat} />
      <SearchBox value={searchQuery} onChange={onSearchChange} />
      <HistoryList
        conversations={conversations}
        activeThreadId={activeThreadId}
        onSelect={onSelectThread}
        onDelete={onDeleteThread}
      />
      <div className="px-4 py-3 border-t border-gray-200 space-y-2">
        {user ? (
          <div className="flex items-center justify-between gap-2">
            <div className="min-w-0">
              <div className="text-xs font-semibold text-gray-800 truncate">{user.username}</div>
              <div className="flex items-center gap-1.5 mt-0.5">
                {badge && (
                  <span className={`inline-block px-1.5 py-0.5 rounded text-[10px] font-medium ${badge.cls}`}>
                    {badge.text}
                  </span>
                )}
                <span className="text-[10px] text-gray-400 truncate">{user.user_id}</span>
              </div>
            </div>
            <div className="flex items-center gap-1 shrink-0">
              <button
                onClick={onSwitchAccount}
                className="text-[11px] text-blue-600 hover:text-blue-700 px-1.5 py-1 rounded hover:bg-blue-50"
              >
                切号
              </button>
              <button
                onClick={onLogout}
                className="text-[11px] text-gray-500 hover:text-red-600 px-1.5 py-1 rounded hover:bg-red-50"
              >
                退出
              </button>
            </div>
          </div>
        ) : (
          <button
            onClick={onSwitchAccount}
            className="w-full text-xs text-blue-600 hover:text-blue-700 font-medium py-1 text-left"
          >
            点击登录 / 切换角色账号
          </button>
        )}
        <div className="text-[10px] text-gray-400">DeepAgent v1.0.0</div>
      </div>
    </aside>
  );
}
