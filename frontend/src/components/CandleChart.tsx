/** 专业 K 线：TradingView lightweight-charts。 */
import { useEffect, useRef } from "react";
import { createChart, ColorType, CandlestickSeries, HistogramSeries } from "lightweight-charts";

type Bar = { time: number; open: number; high: number; low: number; close: number; volume?: number };

export default function CandleChart({ bars }: { bars: Bar[] }) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!ref.current) return;
    const chart = createChart(ref.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "#ffffff" },
        textColor: "#86909c",
        fontFamily: '-apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif',
      },
      grid: {
        vertLines: { color: "#f2f3f5" },
        horzLines: { color: "#f2f3f5" },
      },
      rightPriceScale: { borderColor: "#e5e6eb" },
      timeScale: { borderColor: "#e5e6eb", timeVisible: true },
    });
    const candle = chart.addSeries(CandlestickSeries, {
      upColor: "#1aae7a",
      downColor: "#e5484d",
      borderVisible: false,
      wickUpColor: "#1aae7a",
      wickDownColor: "#e5484d",
    });
    const vol = chart.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" },
      priceScaleId: "vol",
    });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    candle.setData(bars.map((b) => ({ time: b.time as any, open: b.open, high: b.high, low: b.low, close: b.close })));
    vol.setData(
      bars.map((b) => ({
        time: b.time as any,
        value: b.volume || 0,
        color: b.close >= b.open ? "rgba(26,174,122,0.35)" : "rgba(229,72,77,0.35)",
      }))
    );
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [bars]);

  return <div ref={ref} style={{ width: "100%", height: 360 }} />;
}
