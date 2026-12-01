import { AlertCircle, Info, RefreshCw } from "lucide-react";
import type { HistoryState, RunState } from "../model/types";

/** 展示本轮结果，不锁住会话；用户的新消息始终是一次显式执行。 */
export function RunNotice({ run, history, onInspect }: { run?: RunState; history?: HistoryState; onInspect(): void }) {
  if (!run || run.phase === "idle" || run.phase === "sending") return null;
  if (run.phase === "completed") {
    if (!run.warnings?.length) return null;
    return <div className="run-notice warning-notice" role="status"><Info size={17} />
      <div><strong>运行提醒</strong>{run.warnings.map((warning, index) => <p key={index}>{warning === "session_timestamp_update_failed" ? "会话时间更新失败，但回答已生成；请勿重复发送。" : warning}</p>)}</div>
    </div>;
  }
  const unknown = run.phase === "unknown";
  return <div className={`run-notice ${unknown ? "unknown-notice" : "error-notice"}`} role="alert">
    {unknown ? <Info size={18} /> : <AlertCircle size={18} />}
    <div><strong>{unknown ? "结果未确认，请勿重复发送" : run.phase === "cancelled" ? "本轮已收到取消终态" : run.phase === "failed" ? "本轮执行失败" : "本次请求未被执行"}</strong>
      <p>{run.error}</p>{unknown && <p>后端可能仍在执行，也可能已有工具副作用；不会自动重发。历史同步后可输入“继续”，由模型结合已有上下文处理；若后端仍忙，本次新输入会被拒绝。</p>}
      {["failed", "cancelled"].includes(run.phase) && <p>已保留上下文，可在原会话输入“继续”。不会自动重发，已产生的工具副作用不会回滚。</p>}
      {run.runId && <span className="run-id">运行 ID：{run.runId}</span>}
      {unknown && <div className="notice-actions"><button className="text-button" onClick={onInspect} disabled={history?.status === "loading"}><RefreshCw size={14} />{history?.status === "loading" ? "正在读取…" : "读取历史，人工检查"}</button>
      </div>}
    </div>
  </div>;
}
