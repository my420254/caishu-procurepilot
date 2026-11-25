"""
历史会话管理
会话列表 / 消息查询 / 会话删除（强制服务端身份归属校验）
"""
from fastapi import APIRouter, Depends, HTTPException, Query

from ..agent_loader import agent_loader
from ..auth import UserIdentity, assert_thread_access, get_current_user

router = APIRouter(prefix="/api/history", tags=["history"])


@router.get("")
async def list_conversations(
    user_id: str | None = Query(default=None),
    user: UserIdentity = Depends(get_current_user),
):
    """获取会话列表（默认仅查询本人会话，仅 admin 可按 user_id 检索他人）。"""
    target_user_id = user.user_id
    if user_id and user_id != user.user_id:
        if user.role != "admin":
            raise HTTPException(status_code=403, detail="无权查询其他用户的会话列表")
        target_user_id = user_id
    conversations = await agent_loader.get_conversations(target_user_id)
    return {"conversations": conversations}


@router.get("/{thread_id}/messages")
async def get_messages(
    thread_id: str,
    user: UserIdentity = Depends(get_current_user),
):
    """获取指定会话的消息列表"""
    owner_user_id = await agent_loader.get_conversation_user_id(thread_id)
    assert_thread_access(user, owner_user_id)
    messages = await agent_loader.get_display_messages(thread_id)
    return {"thread_id": thread_id, "messages": messages}


@router.delete("/{thread_id}")
async def delete_conversation(
    thread_id: str,
    user: UserIdentity = Depends(get_current_user),
):
    """删除会话"""
    owner_user_id = await agent_loader.get_conversation_user_id(thread_id)
    assert_thread_access(user, owner_user_id)
    await agent_loader.delete_conversation(thread_id)
    return {"success": True, "message": f"会话 {thread_id} 已删除"}
