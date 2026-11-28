"use client";

import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Bot, Download, ThumbsDown, ThumbsUp, User } from "lucide-react";
import { ChatMessage } from "@/lib/types";
import {
  fetchDownloadBlob,
  isProtectedDownloadHref,
  submitChatFeedback,
  triggerAuthenticatedDownload,
} from "@/lib/api";
import ToolCallDisplay from "./ToolCallDisplay";

function ProtectedImage({ src, alt }: { src: string; alt?: string }) {
  const [blobUrl, setBlobUrl] = useState<string>("");
  const [error, setError] = useState<string>("");

  useEffect(() => {
    let active = true;
    let createdUrl = "";
    fetchDownloadBlob(src)
      .then((blob) => {
        if (!active) return;
        createdUrl = URL.createObjectURL(blob);
        setBlobUrl(createdUrl);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "图片加载失败");
      });
    return () => {
      active = false;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [src]);

  if (error) {
    return (
      <span className="inline-flex items-center gap-1.5 text-xs text-red-600 bg-red-50 px-2.5 py-1 rounded border border-red-200">
        {alt || "图表"}（{error}）
      </span>
    );
  }
  if (!blobUrl) {
    return <span className="text-xs text-gray-400">正在安全加载图表...</span>;
  }
  return (
    <span className="block my-2">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={blobUrl} alt={alt || "可视化图表"} className="max-w-full rounded-lg border border-gray-200 shadow-xs" />
      <button
        type="button"
        onClick={() => void triggerAuthenticatedDownload(src)}
        className="mt-1.5 inline-flex items-center gap-1 text-xs text-blue-600 hover:text-blue-800 hover:underline"
      >
        <Download size={12} />
        下载高清原图
      </button>
    </span>
  );
}

interface Props {
  threadId?: string | null;
  message: ChatMessage;
  isStreaming?: boolean;
  showToolCalls?: boolean;
}

export default function MessageBubble({
  threadId,
  message,
  isStreaming,
  showToolCalls = true,
}: Props) {
  const isUser = message.role === "user";
  const [rating, setRating] = useState<"up" | "down" | null>(message.feedback ?? null);
  const [showReasons, setShowReasons] = useState(false);

  useEffect(() => {
    setRating(message.feedback ?? null);
  }, [message.feedback, message.id]);

  const handleFeedback = async (nextRating: "up" | "down", comment = "") => {
    if (!threadId) return;
    setRating(nextRating);
    if (nextRating === "down" && !comment) {
      setShowReasons(true);
    } else {
      setShowReasons(false);
    }
    try {
      await submitChatFeedback(threadId, {
        message_id: message.id,
        rating: nextRating,
        comment,
      });
    } catch {
      // 保留本地 UI 状态同时静默防崩，具体权限/网络错误由后端日志可观测
    }
  };

  return (
    <div
      className={`flex gap-3 animate-fade-in ${isUser ? "justify-end" : "justify-start"}`}
    >
      {!isUser && (
        <div className="w-8 h-8 rounded-full bg-blue-100 flex items-center justify-center shrink-0 mt-1">
          <Bot size={16} className="text-blue-600" />
        </div>
      )}

      <div
        className={`rounded-2xl px-4 py-3 ${
          isUser
            ? "max-w-[75%] bg-[#2563EB] text-white rounded-br-md"
            : "max-w-[min(100%,52rem)] min-w-0 bg-white border border-gray-200 text-gray-800 rounded-bl-md shadow-sm"
        }`}
      >
        {/* 工具调用展示 */}
        {!isUser && showToolCalls && message.toolCalls && message.toolCalls.length > 0 && (
          <div className="mb-2">
            {message.toolCalls.map((tc) => (
              <ToolCallDisplay key={tc.id} toolCall={tc} />
            ))}
          </div>
        )}

        {/* 消息内容 */}
        {isUser ? (
          <p className="text-sm whitespace-pre-wrap">{message.content}</p>
        ) : !message.content ? (
          <div className="flex items-center gap-1.5 py-1">
            <span className="w-2 h-2 bg-blue-500 rounded-full inline-block animate-bounce [animation-delay:0ms]" />
            <span className="w-2 h-2 bg-blue-500 rounded-full inline-block animate-bounce [animation-delay:150ms]" />
            <span className="w-2 h-2 bg-blue-500 rounded-full inline-block animate-bounce [animation-delay:300ms]" />
          </div>
        ) : (
          <div className="text-sm markdown-body">
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={{
                table: ({ children }) => (
                  <div className="my-2 overflow-x-auto">
                    <table>{children}</table>
                  </div>
                ),
                img: ({ src, alt }) => {
                  const s = typeof src === "string" ? src : "";
                  if (isProtectedDownloadHref(s)) {
                    return <ProtectedImage src={s} alt={alt} />;
                  }
                  // eslint-disable-next-line @next/next/no-img-element
                  return <img src={s} alt={alt || ""} className="max-w-full rounded-lg" />;
                },
                a: ({ href, children }) => {
                  if (isProtectedDownloadHref(href)) {
                    return (
                      <button
                        type="button"
                        onClick={() => href && void triggerAuthenticatedDownload(href)}
                        className="inline-flex items-center gap-1 text-blue-600 hover:text-blue-800 underline font-medium"
                      >
                        <Download size={13} />
                        {children}
                      </button>
                    );
                  }
                  return (
                    <a href={href} target="_blank" rel="noopener noreferrer" className="text-blue-600 hover:underline">
                      {children}
                    </a>
                  );
                },
              }}
            >
              {message.content}
            </ReactMarkdown>
            {isStreaming && (
              <span className="inline-block w-[2px] h-[1em] bg-blue-500 ml-0.5 align-middle animate-pulse" />
            )}
          </div>
        )}

        {/* 来源标识 */}
        {!isUser && message.source && message.source !== "main" && (
          <div className="mt-2 pt-1.5 border-t border-gray-100">
            <span className="text-[10px] text-gray-400">
              来自: {message.source === "analyst" ? "采枢·采购分析专家" : "采枢·采购订单专家"}
            </span>
          </div>
        )}

        {/* 👍 / 👎 反馈交互 */}
        {!isUser && !isStreaming && Boolean(message.content) && Boolean(threadId) && (
          <div className="mt-2 pt-1.5 border-t border-gray-100 flex flex-wrap items-center gap-2">
            <button
              type="button"
              aria-label="点赞"
              onClick={() => void handleFeedback("up")}
              className={`inline-flex items-center gap-1 text-xs px-1.5 py-0.5 rounded transition-colors ${
                rating === "up"
                  ? "text-emerald-600 bg-emerald-50"
                  : "text-gray-400 hover:text-emerald-600 hover:bg-gray-50"
              }`}
            >
              <ThumbsUp size={12} />
            </button>
            <button
              type="button"
              aria-label="点踩"
              onClick={() => void handleFeedback("down")}
              className={`inline-flex items-center gap-1 text-xs px-1.5 py-0.5 rounded transition-colors ${
                rating === "down"
                  ? "text-rose-600 bg-rose-50"
                  : "text-gray-400 hover:text-rose-600 hover:bg-gray-50"
              }`}
            >
              <ThumbsDown size={12} />
            </button>
            {showReasons && (
              <div className="flex items-center gap-1.5 text-[11px]">
                {["数据不准", "选错工具", "答非所问"].map((tag) => (
                  <button
                    key={tag}
                    type="button"
                    onClick={() => void handleFeedback("down", tag)}
                    className="px-2 py-0.5 rounded-full border border-rose-200 text-rose-600 hover:bg-rose-50"
                  >
                    {tag}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {isUser && (
        <div className="w-8 h-8 rounded-full bg-gray-200 flex items-center justify-center shrink-0 mt-1">
          <User size={16} className="text-gray-600" />
        </div>
      )}
    </div>
  );
}
