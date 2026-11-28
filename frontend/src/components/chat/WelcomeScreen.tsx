"use client";

import { CapabilityCard, RoleType } from "@/lib/types";
import CapabilityCardComponent from "@/components/common/CapabilityCard";

const CARDS: CapabilityCard[] = [
  {
    icon: "📊",
    title: "供应商分析",
    description: "对供应商进行多维度数据分析，生成可视化图表报告",
    prompt: "帮我对所有供应商进行综合分析，生成对比图表",
    roles: ["buyer", "approver", "admin"],
  },
  {
    icon: "🛒",
    title: "采购下单",
    description: "智能创建采购订单，支持数据补充和审批流程",
    prompt: "帮我新增一个采购订单",
    roles: ["buyer", "approver", "admin"],
  },
  {
    icon: "✅",
    title: "待审批订单",
    description: "查看待审核采购单，核验明细并执行审批推进",
    prompt: "查一下当前所有待审核（status=0）的采购订单并汇总金额",
    roles: ["approver", "admin"],
  },
  {
    icon: "📦",
    title: "库存预警",
    description: "实时监控库存水位，及时发现低库存零部件",
    prompt: "查看当前库存预警信息",
    roles: ["buyer", "approver", "warehouse", "admin"],
  },
  {
    icon: "🔍",
    title: "零部件查询",
    description: "快速检索零部件信息、价格及供应商关联",
    prompt: "查询谐波减速机和伺服电机的库存和价格",
    roles: ["buyer", "approver", "warehouse", "admin"],
  },
  {
    icon: "🏭",
    title: "物料出入库",
    description: "登记零部件入库与领用出库，更新实时库存台账",
    prompt: "帮我查看 A区-精密传动库 的库存，并说明如何办理出入库",
    roles: ["warehouse"],
  },
  {
    icon: "📋",
    title: "全库盘点",
    description: "执行全库库存盘点核查，生成库存健康度报表",
    prompt: "执行一次全库库存盘点核查，并生成库存健康度分析",
    roles: ["warehouse"],
  },
];

const ROLE_LABELS: Record<RoleType, string> = {
  buyer: "采购员 (buyer) · 可查询/比价/提单/画图，受 SoD 约束不可审批订单",
  approver: "审批主管 (approver) · 可查询/分析/提单/审批订单，受 SoD 硬校验防自审自批",
  warehouse: "库管员 (warehouse) · 继承全量只读查询与出入库权限，物理隔离下单审批与外网比价",
  admin: "管理员 (admin) · 拥有全量 23 项原子业务工具与管理权限",
};

interface Props {
  role?: RoleType;
  onPromptClick: (prompt: string) => void;
}

export default function WelcomeScreen({ role = "buyer", onPromptClick }: Props) {
  const visibleCards = CARDS.filter((c) => !c.roles || c.roles.includes(role));

  return (
    <div className="flex-1 flex flex-col items-center justify-center px-8">
      <div className="max-w-2xl w-full text-center">
        {/* 标题 */}
        <h1 className="text-2xl font-bold text-gray-900 mb-2">
          采枢（CaiShu）· 企业级 AI 采购副驾驶
        </h1>
        <p className="text-sm text-gray-500 mb-8">
          {ROLE_LABELS[role]}
        </p>

        {/* 功能卡片 2x2 */}
        <div className="grid grid-cols-2 gap-4">
          {visibleCards.map((card) => (
            <CapabilityCardComponent
              key={card.title}
              card={card}
              onClick={onPromptClick}
            />
          ))}
        </div>
      </div>
    </div>
  );
}
