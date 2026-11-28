"use client";

import { useState, useCallback, useEffect } from "react";
import { Conversation } from "@/lib/types";
import { getConversations, deleteConversation } from "@/lib/api";

export function useHistory(enabled: boolean = true) {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");

  const refresh = useCallback(async () => {
    if (!enabled) return;
    setLoading(true);
    setError(null);
    try {
      const data = await getConversations();
      setConversations(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载历史会话失败");
    } finally {
      setLoading(false);
    }
  }, [enabled]);

  useEffect(() => {
    if (!enabled) {
      setConversations([]);
      return;
    }
    refresh();
    const onFocus = () => refresh();
    window.addEventListener("focus", onFocus);
    return () => {
      window.removeEventListener("focus", onFocus);
    };
  }, [enabled, refresh]);

  const remove = useCallback(
    async (threadId: string) => {
      try {
        await deleteConversation(threadId);
        setConversations((prev) =>
          prev.filter((c) => c.thread_id !== threadId)
        );
      } catch (err) {
        setError(err instanceof Error ? err.message : "删除会话失败");
      }
    },
    []
  );

  const filtered = searchQuery.trim()
    ? conversations.filter((c) =>
        c.title.toLowerCase().includes(searchQuery.toLowerCase())
      )
    : conversations;

  return {
    conversations: filtered,
    loading,
    error,
    searchQuery,
    setSearchQuery,
    refresh,
    remove,
  };
}
