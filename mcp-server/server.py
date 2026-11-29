from datetime import datetime
from zoneinfo import ZoneInfo
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("SimpleTools")


@mcp.tool()
def get_current_time(timezone: str = "Asia/Taipei") -> str:
    """取得指定時區的目前時間（預設 Asia/Taipei）。"""
    now = datetime.now(ZoneInfo(timezone))
    return now.strftime("%Y-%m-%d %H:%M:%S %Z")


@mcp.tool()
def get_price(item: str) -> int:
    """查詢商品的原價（元）。可查詢的商品：apple、orange、banana（英文名稱）。
    只要問題涉及某個商品的價格或折扣，而使用者沒有明確給出價格，就必須先呼叫此工具。"""
    prices = {"apple": 50, "orange": 30, "banana": 10}
    key = item.strip().lower()
    if key not in prices:
        raise ValueError(f"找不到商品「{item}」。可查詢的商品：{', '.join(prices)}")
    return prices[key]


@mcp.tool()
def calc_discount(price: float, discount_rate: float) -> float:
    """計算折扣後金額，例如 discount_rate=0.8 代表八折。
    price 必須是實際的商品原價：使用者提供的價格，或 get_price 查到的價格，不可自行假設。"""
    return round(price * discount_rate, 2)


if __name__ == "__main__":
    # 監聽 0.0.0.0:8001，路徑為 /mcp
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8001)
