# 文件路径：tools/weather_tool.py

import httpx

from config import settings
from utils.logger import logger


async def get_realtime_weather(city_name: str) -> str:
    """
    查询实时天气：

    用户提供的地点名称
    -> 高德地理编码
    -> 获取行政区 adcode
    -> 高德实时天气
    -> 返回天气结果
    """

    city_name = city_name.strip()

    logger.info(
        f" [Weather Tool] 开始查询实时天气，地点: {city_name}"
    )

    try:
        async with httpx.AsyncClient(
            timeout=settings.weather_api_timeout
        ) as client:

            # ==========================================
            # 1. 地点名称 -> 高德行政区 adcode
            # ==========================================
            geocode_response = await client.get(
                "https://restapi.amap.com/v3/geocode/geo",
                params={
                    "address": city_name,
                    "key": settings.amap_web_key,
                    "output": "JSON",
                },
            )

            geocode_response.raise_for_status()

            geocode_data = geocode_response.json()

            # 高德接口本身返回失败
            if geocode_data.get("status") != "1":
                error_info = geocode_data.get(
                    "info",
                    "未知错误"
                )

                logger.warning(
                    f" [Weather Tool] "
                    f"高德地理编码请求失败: {error_info}"
                )

                return (
                    "抱歉，地点解析服务暂时不可用，"
                    "请稍后再试。"
                )

            geocodes = geocode_data.get(
                "geocodes",
                []
            )

            # 请求成功，但是没有找到对应地点
            if not geocodes:
                logger.warning(
                    f" [Weather Tool] "
                    f"没有找到地点: {city_name}"
                )

                return (
                    f"抱歉，没有找到“{city_name}”"
                    f"对应的地理位置。"
                )

            location = geocodes[0]

            adcode = location.get(
                "adcode"
            )

            province = location.get(
                "province",
                ""
            )

            city = location.get(
                "city",
                ""
            )

            district = location.get(
                "district",
                ""
            )

            # 高德部分空字段可能不是字符串，
            # 所以这里只保留真正的字符串。
            if not isinstance(province, str):
                province = ""

            if not isinstance(city, str):
                city = ""

            if not isinstance(district, str):
                district = ""

            if not adcode:
                logger.warning(
                    f" [Weather Tool] "
                    f"地点没有返回 adcode: {city_name}"
                )

                return (
                    f"抱歉，没有获取到“{city_name}”"
                    f"对应的行政区编码。"
                )

            resolved_location = (
                f"{province}{city}{district}"
            )

            if not resolved_location:
                resolved_location = city_name

            logger.info(
                f" [Weather Tool] 地点解析成功 | "
                f"原始地点: {city_name} | "
                f"解析地点: {resolved_location} | "
                f"adcode: {adcode}"
            )

            # ==========================================
            # 2. adcode -> 高德实时天气
            # ==========================================
            weather_response = await client.get(
                "https://restapi.amap.com/v3/weather/weatherInfo",
                params={
                    "city": adcode,
                    "key": settings.amap_web_key,
                    "extensions": "base",
                    "output": "JSON",
                },
            )

            weather_response.raise_for_status()

            weather_data = weather_response.json()

            if weather_data.get("status") != "1":
                error_info = weather_data.get(
                    "info",
                    "未知错误"
                )

                logger.warning(
                    f" [Weather Tool] "
                    f"高德天气查询失败: {error_info}"
                )

                return (
                    "抱歉，天气服务暂时不可用，"
                    "请稍后再试。"
                )

            weather_list = weather_data.get(
                "lives",
                []
            )

            if not weather_list:
                logger.warning(
                    f" [Weather Tool] "
                    f"没有获取到实时天气: "
                    f"{resolved_location}"
                )

                return (
                    f"抱歉，暂时没有获取到"
                    f"{resolved_location}的实时天气。"
                )

            weather = weather_list[0]

            weather_province = weather.get(
                "province",
                ""
            )

            weather_city = weather.get(
                "city",
                resolved_location
            )

            weather_text = weather.get(
                "weather",
                "未知"
            )

            temperature = weather.get(
                "temperature",
                "未知"
            )

            humidity = weather.get(
                "humidity",
                "未知"
            )

            wind_direction = weather.get(
                "winddirection",
                "未知"
            )

            wind_power = weather.get(
                "windpower",
                "未知"
            )

            report_time = weather.get(
                "reporttime",
                "未知"
            )

            # ==========================================
            # 3. 整理工具返回结果
            # ==========================================
            display_location = (
                f"{weather_province}{weather_city}"
            )

            weather_result = (
                f"【实时天气情报】"
                f"地点：{display_location}；"
                f"天气：{weather_text}；"
                f"温度：{temperature}℃；"
                f"空气湿度：{humidity}%；"
                f"风向：{wind_direction}风；"
                f"风力：{wind_power}级；"
                f"数据发布时间：{report_time}。"
            )

            logger.info(
                f" [Weather Tool] "
                f"成功获取天气数据: "
                f"{weather_result}"
            )

            return weather_result

    except httpx.TimeoutException:
        logger.warning(
            f" [Weather Tool] "
            f"天气服务请求超时 | "
            f"地点: {city_name}"
        )

        return (
            f"抱歉，查询 {city_name} 天气时服务超时，"
            f"请稍后再试。"
        )

    except Exception as e:
        logger.opt(exception=True).error(
            " [Weather Tool] 获取天气失败: {}",
            e
        )

        return (
            "外部天气服务暂时不可用，"
            "请稍后再试。"
        )