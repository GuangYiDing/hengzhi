/** Ant Design 浅色商业主题。 */
import type { ThemeConfig } from "antd";

export const theme: ThemeConfig = {
  token: {
    colorPrimary: "#139e8a",
    colorInfo: "#139e8a",
    colorSuccess: "#1aae7a",
    colorError: "#e5484d",
    colorBgLayout: "#f4f6f8",
    colorBgContainer: "#ffffff",
    colorText: "#1d2129",
    colorTextSecondary: "#86909c",
    colorBorder: "#e5e6eb",
    borderRadius: 10,
    fontFamily:
      '-apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", "Segoe UI", sans-serif',
    boxShadow: "0 1px 2px rgba(0,0,0,0.04), 0 8px 24px rgba(15,23,42,0.04)",
  },
  components: {
    Layout: {
      headerBg: "#ffffff",
      headerHeight: 64,
      headerPadding: "0",
      bodyBg: "#f4f6f8",
    },
    Card: {
      headerFontSize: 14,
      headerHeight: 48,
      paddingLG: 20,
    },
    Statistic: {
      titleFontSize: 13,
    },
  },
};
