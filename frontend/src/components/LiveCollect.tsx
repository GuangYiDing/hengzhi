/** 采集看板：数据跟总览同一条请求，不再自己轮询。 */
import { Badge, Card, Empty, Tag, Typography } from "antd";
import type { LiveFeed } from "../types";

function ago(iso: string | null) {
  if (!iso) return "—";
  const t = new Date(iso).getTime();
  if (!t) return "—";
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `${s} 秒前`;
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  return iso.slice(11, 19);
}

export default function LiveCollect({ live, onOpen }: { live?: LiveFeed | null; onOpen: (symbol: string) => void }) {

  const factors = live?.factors || [];
  const headlines = live?.headlines || [];
  const fng = live?.fng || {};
  const mcap = live?.mcap || {};
  const cal = live?.calendar || {};

  return (
    <Card
      className="hz-collect"
      title="信息采集"
      extra={
        <Badge
          status={live?.ok === false ? "warning" : "processing"}
          text={live?.ok === false ? live.error || "采集异常" : `持续采集 · ${ago(live?.last_at || null)}`}
        />
      }
      style={{ marginBottom: 16 }}
    >
      {live?.watch?.labels?.length ? (
        <div className="hz-watch">
          <Typography.Text type="secondary">最近异动</Typography.Text>
          {live.watch.labels.slice(0, 6).map((lab) => (
            <Tag key={lab} color="gold">
              {lab}
            </Tag>
          ))}
          {live.watch.ts ? (
            <Typography.Text type="secondary">{ago(live.watch.ts)}</Typography.Text>
          ) : null}
        </div>
      ) : null}

      <div className="hz-metrics">
        <div className="hz-metric">
          <div className="lab">恐慌贪婪</div>
          <div className="val">
            {fng.value ?? "—"} {fng.class || ""}
          </div>
        </div>
        <div className="hz-metric">
          <div className="lab">BTC 占比</div>
          <div className="val">{mcap.btc_d != null ? Number(mcap.btc_d).toFixed(1) + "%" : "—"}</div>
        </div>
        <div className="hz-metric">
          <div className="lab">已存新闻</div>
          <div className="val">{live?.news ?? 0}</div>
        </div>
        <div className="hz-metric">
          <div className="lab">{cal.soon ? "即将公布" : "下一宏观"}</div>
          <div className="val" title={cal.text || ""}>
            {cal.next || cal.text || "—"}
          </div>
        </div>
      </div>

      {factors.length ? (
        <div className="hz-coins">
          {factors.map((f) => (
            <div key={f.symbol} className="hz-coin" onClick={() => onOpen(f.symbol)}>
              <div className="hz-coin-k">{String(f.symbol).replace("USDT", "")}</div>
              <div className="hz-coin-p">{fmtMark(f.mark)}</div>
              <div className={"hz-coin-s " + (f.rsi_hint === "超买" ? "down" : f.rsi_hint === "超卖" ? "up" : "")}>
                RSI {f.rsi == null ? "—" : Number(f.rsi).toFixed(1)}
                {f.funding_hint && f.funding_hint !== "n/a" && f.funding_hint !== "正常" ? ` · ${f.funding_hint}` : ""}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="第一轮因子入库后会显示启用品种行情" />
      )}

      <Typography.Text type="secondary">最新新闻</Typography.Text>
      <div className="hz-news">
        {headlines.length ? (
          headlines.map((n: any) => (
            <div key={n.id} className="hz-news-row">
              <span className="hz-news-src">{n.source}</span>
              {n.url ? (
                <Typography.Link href={n.url} target="_blank">
                  {n.title}
                </Typography.Link>
              ) : (
                <span>{n.title}</span>
              )}
            </div>
          ))
        ) : (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="正在抓新闻" />
        )}
      </div>
    </Card>
  );
}

function fmtMark(v: number) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  return n.toFixed(n > 100 ? 1 : n > 1 ? 4 : 5);
}
