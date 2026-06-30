"""
example03 - 读取表格图片信息

Author: 刘律辰
Date: 2026/3/24
"""

import os
from openai import OpenAI

client = OpenAI(
    api_key=os.getenv("DEV_AGI_API_KEY"),
    base_url=os.getenv("DEV_AGI_URL")
)


def get_response(message_data):
    return client.chat.completions.create(
        model='qwen3.6-plus',
        messages=message_data
    )

messages = [{"role": "user", "content": "我想知道2026年6月25日，上海的未来一周天气怎样"}]

response = get_response(messages)

print(response)

print(response.choices[0].message.content)
