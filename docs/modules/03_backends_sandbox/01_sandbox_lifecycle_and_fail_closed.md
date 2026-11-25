# 03_backends_sandbox：7 层安全 Docker 沙箱、五态生命周期与 Proxy 热替换

> **文件归属**：[`src/agent/backends/sandbox_setup.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/sandbox_setup.py)、[`sandbox_manager.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/sandbox_manager.py)、[`custom_opensandbox.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/custom_opensandbox.py)、[`sandbox_proxy.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/sandbox_proxy.py)、[`sandbox_holder.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/sandbox_holder.py)、[`seccomp.json`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/seccomp.json)  
> **模块定位**：B 端采购分析师子 Agent 执行 Python 数据统计、生成 26 种 Matplotlib/Seaborn 图表及多格式文档的安全隔离运行底座。实现 7 层内核安全加固、Fail-Closed 拒绝宿主降级、`SandboxManager` 五态生命周期管理与 `SandboxBackendProxy + ContextVar` 无感热替换。

---

## 一、模块职责与 7 层纵深防御架构

### 1. 7 层安全防护参数（核自 [`create_secure_sandbox`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/sandbox_setup.py#L70-L170)）
1. **只读根文件系统 (`read_only=True`)**：除可控内存挂点外，禁止篡改系统二进制文件与系统配置；
2. **分域可写 `tmpfs` 隔离**：
   - `/tmp`：`rw,noexec,nosuid,size=...`（严格禁止临时区执行恶意二进制）；
   - `/workspace`：`rw,nosuid,nodev,size=256m`（P5 刻意移除 `noexec`，允许 `matplotlib`/`numpy` C 扩展正常工作，第三方依赖通过 `PIP_TARGET=/workspace/python-packages` 安装于工作区）；
   - `/skills`：`rw,nosuid,nodev,size=128m`（专供 `SkillsSyncMiddleware` 同步技能供容器读）；
3. **计算资源配额 (`mem_limit` / `nano_cpus`)**：严控内存与 CPU，防止复杂报表计算 OOM 拖垮宿主机；
4. **网络隔离 (`network_mode="none"`)**：完全切断外网访问，堵死容器反弹 Shell 与内网探测路径；
5. **Capability 最小化 (`cap_drop=["ALL"]` + 仅补必需 4 项)**；
6. **Seccomp 系统调用白名单 (`seccomp.json`) + `no-new-privileges:true`** 阻止提权；
7. **PID 数量封顶 (`pids_limit=256`)**：彻底免疫 Fork Bomb 进程炸弹。

### 2. Fail-Closed 策略（P6 安全底线）
无论是 `sandbox_setup.py` 创建容器遇 Docker 策略受限，还是 `main_agent.py` 装配时连接不上 Docker 守护进程：**默认一律 Fail-Closed 抛出 `RuntimeError` 中断启动**，严禁悄悄回退无保护基础容器或宿主机 `LocalShellBackend`（除非显式调试开关 `ALLOW_UNSAFE_LOCAL_SHELL=true`）。

---

## 二、五态生命周期与 `Proxy + ContextVar` 状态/时序机制

### 1. 容器五态状态流转 (`SandboxState`)

```mermaid
stateDiagram-v2
    [*] --> WARM: SandboxManager 启动补pool<br/>(SANDBOX_WARM_POOL_SIZE=1)
    WARM --> CLAIMED: 用户请求 get_sandbox(user_id) 秒级认领
    CLAIMED --> CACHED: 会话活跃并写入 PG agent_sandbox_cache<br/>(支持跨重启接管存活容器)
    CACHED --> CLAIMED: 容器 ping() 健康检查通过复用
    CLAIMED --> CREATING: 健康检查失败或超时重建
    CREATING --> CLAIMED: 创建就绪并通过 SandboxBackendProxy._swap 替换
    CACHED --> DESTROYED: 超过 SANDBOX_IDLE_TIMEOUT_MINUTES(30m) 且 active_runs==0 回收
```

### 2. 并发请求级 `ContextVar` 绑定与无感热替换时序图

```mermaid
sequenceDiagram
    autonumber
    participant ChatAPI as api/chat.py
    participant Holder as sandbox_holder (ContextVar)
    participant HealthMW as SandboxHealthMiddleware
    participant Manager as SandboxManager
    participant Proxy as SandboxBackendProxy
    participant DockerEng as Docker Daemon & PG Cache

    ChatAPI->>Manager: acquire_lease(user_id) (active_runs +1 防并发回收!)
    ChatAPI->>Holder: bind_sandbox(user_id) 绑定本协程专属 ContextVar
    ChatAPI->>HealthMW: before_agent()
    HealthMW->>Manager: 检查 ping() 健康探测 (按 check_interval=30s 限频)
    alt 容器健康
        Manager-->>HealthMW: 正常复用
    else 容器意外宕机或被 OOM 杀死
        HealthMW->>Manager: rebuild_sandbox(user_id)
        Manager->>DockerEng: create_secure_sandbox & 更新 PG agent_sandbox_cache
        DockerEng-->>Manager: 返回新 CustomOpenSandbox 实例
        Manager-->>HealthMW: 返回 replacement
        HealthMW->>Proxy: proxy.swap_backend(replacement) 原子替换内部引用
        HealthMW->>HealthMW: on_rebuild(_rehydrate_after_sandbox_rebuild)<br/>重置 Skills 缓存并立即回填容器 /skills
    end
    Note over ChatAPI,Proxy: 图表工具通过 sandbox_holder.get_sandbox() 读取 Proxy，全程零感知重建!
    ChatAPI->>Holder: finally: reset_sandbox() & release_lease(user_id)
```

---

## 三、关键源码细节

1. **为什么 `SandboxEntry` 需要 `active_runs` 租约计数 (`acquire_lease / release_lease`)？**
   - 后台维护线程每 60 秒扫描清理超过 `30 分钟` 未活跃的容器。如果正好有一个长时报表计算运行至第 31 分钟而未刷新 `last_active_at`，没有租约保护就会被维护线程半途 `stop/remove` 杀掉！在 `chat.py` 进流加 `acquire_lease`（`active_runs += 1`）并配对 `finally: release_lease` 后，维护线程遇到 `active_runs > 0` 绝不销毁在途容器。
2. **为什么注册给工具的是 `SandboxBackendProxy` 而不是裸 `CustomOpenSandbox`？**
   - `CompositeBackend`、`FilesystemMiddleware` 与各种工具在图构建时就持有了后端对象的固定指针。如果重建容器后不能原地更新这层指针，所有已装配工具将继续调用报废容器句柄。引入轻量转发代理 `SandboxBackendProxy`，重建时原地切换其底下的实际沙箱实例并回调 `_rehydrate_after_sandbox_rebuild` 重新灌入项目脚本与用户定制技能，实现真·热自愈。

---

## 四、常见陷阱与面试提问点

- **常见陷阱**：曾因给 `/workspace` 挂载 `noexec` 导致带 `.so` 原生扩展的科学计算库异常；P5 已移至只允许 `/tmp` 带 `noexec`、保留 `/workspace` 可执行但靠 `seccomp` + `cap-drop` + `network=none` + 只读根目录锁死宿主机逃逸。
- **高频面试题**：多用户同时向 FastAPI 发起画图请求，`document_generator` / `chart_generator` 怎么知道自己该把文件写进张三的容器还是李四的容器？（每个用户通过 `AgentLoader` 持独立会话，并在 `chat.py` 入口用 `bind_sandbox(user_id)` 将 `ContextVar` 绑定到当前协程；加上每个 `AgentSession` 的 `run_lock` 让同用户多轮不踩目录、不同用户靠 `ContextVar` 彻底并发隔离。）
