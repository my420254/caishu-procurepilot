"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Sidebar from "@/components/sidebar/Sidebar";
import ChatArea from "@/components/chat/ChatArea";
import LoginModal from "@/components/auth/LoginModal";
import { useChat } from "@/hooks/useChat";
import { useHistory } from "@/hooks/useHistory";
import { clearAccessToken, fetchMe, getChatState, getMessages } from "@/lib/api";
import { ChatMessage, InterruptData, UserIdentity } from "@/lib/types";

export default function Home() {
  const chat = useChat();
  const wasStreaming = useRef(false);
  const [user, setUser] = useState<UserIdentity | null>(null);
  const [loginOpen, setLoginOpen] = useState(false);
  const history = useHistory(Boolean(user));

  useEffect(() => {
    fetchMe()
      .then((me) => {
        setUser(me);
        setLoginOpen(false);
      })
      .catch(() => {
        setUser(null);
        setLoginOpen(true);
      });
  }, []);

  // 聊天结束后自动刷新历史列表
  useEffect(() => {
    if (wasStreaming.current && !chat.streaming) {
      // 延迟 500ms 等待后端保存完成
      const timer = setTimeout(() => history.refresh(), 500);
      return () => clearTimeout(timer);
    }
    wasStreaming.current = chat.streaming;
  }, [chat.streaming, history]);

  const handleSelectThread = useCallback(
    async (threadId: string) => {
      try {
        const [rawMessages, stateData] = await Promise.all([
          getMessages(threadId),
          getChatState(threadId).catch(() => null),
        ]);
        const list = Array.isArray(rawMessages) ? rawMessages : [];
        const msgs: ChatMessage[] = list.map(
          (m: Record<string, unknown>, idx: number) => ({
            id: (m.id as string) || `msg-${idx}`,
            role: (m.role as "user" | "assistant") || "assistant",
            content: (m.content as string) || "",
            source: m.source as string | undefined,
            toolCalls: m.toolCalls as ChatMessage["toolCalls"],
            timestamp: (m.timestamp as number) || Date.now(),
          })
        );
        const pendingInterrupt: InterruptData | null =
          stateData?.interrupted && stateData?.interrupt
            ? (stateData.interrupt as InterruptData)
            : null;
        chat.loadThread(threadId, msgs, pendingInterrupt);
      } catch (err) {
        console.error("Failed to load conversation:", err);
      }
    },
    [chat]
  );

  const handleDeleteThread = useCallback(
    (threadId: string) => {
      history.remove(threadId);
      if (threadId === chat.threadId) {
        chat.newChat();
      }
    },
    [history, chat]
  );

  const handleSupplement = useCallback(
    (text: string) => {
      chat.resumeWith(text);
    },
    [chat]
  );

  const handleApprove = useCallback(() => {
    chat.resumeWith({ decisions: [{ type: "approve" }] });
  }, [chat]);

  const handleEdit = useCallback(
    (editedArgs: Record<string, unknown>, toolName: string) => {
      chat.resumeWith({
        decisions: [
          {
            type: "edit",
            edited_action: {
              name: toolName,
              args: editedArgs,
            },
          },
        ],
      });
    },
    [chat]
  );

  const handleReject = useCallback(
    (reason?: string) => {
      chat.resumeWith({
        decisions: [
          {
            type: "reject",
            message: reason || "人工拒绝执行该操作",
          },
        ],
      });
    },
    [chat]
  );

  const handleLoginSuccess = useCallback(
    (loggedInUser: UserIdentity) => {
      setUser(loggedInUser);
      setLoginOpen(false);
      chat.newChat();
      history.refresh();
    },
    [chat, history]
  );

  const handleLogout = useCallback(() => {
    clearAccessToken();
    setUser(null);
    chat.newChat();
    setLoginOpen(true);
  }, [chat]);

  return (
    <div className="flex h-screen overflow-hidden">
      <Sidebar
        conversations={history.conversations}
        activeThreadId={chat.threadId}
        searchQuery={history.searchQuery}
        user={user}
        onSearchChange={history.setSearchQuery}
        onNewChat={chat.newChat}
        onSelectThread={handleSelectThread}
        onDeleteThread={handleDeleteThread}
        onSwitchAccount={() => setLoginOpen(true)}
        onLogout={handleLogout}
      />
      <ChatArea
        threadId={chat.threadId}
        messages={chat.messages}
        streaming={chat.streaming}
        thinking={chat.thinking}
        interrupted={chat.interrupted}
        interruptData={chat.interruptData}
        todoItems={chat.todoItems}
        todoVisible={chat.todoVisible}
        pendingQueue={chat.pendingQueue}
        phase={chat.phase}
        phaseLabel={chat.phaseLabel}
        userRole={user?.role}
        onSend={chat.sendMessage}
        onSupplement={handleSupplement}
        onApprove={handleApprove}
        onEdit={handleEdit}
        onReject={handleReject}
      />
      <LoginModal
        open={loginOpen}
        canClose={Boolean(user)}
        onClose={() => setLoginOpen(false)}
        onSuccess={handleLoginSuccess}
      />
    </div>
  );
}
