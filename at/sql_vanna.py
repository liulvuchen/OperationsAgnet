"""
使用 DeepSeek 进行数据表查询的 SQL 智能体

Author: 自动生成
Date: 2026/4/24
"""

import os
import logging
from langchain_community.agent_toolkits.sql.base import create_sql_agent
from langchain_community.agent_toolkits.sql.toolkit import SQLDatabaseToolkit
from langchain_community.utilities.sql_database import SQLDatabase
from langchain_openai import ChatOpenAI

# 配置日志
logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)

# 禁用 httpx 日志
logging.getLogger("httpx").setLevel(logging.WARNING)

# 数据库连接信息
db_user = "student123"
db_password = "student321"
db_host = "rm-uf6z891lon6dxuqblqo.mysql.rds.aliyuncs.com:3306"
db_name = "life_insurance"

# 构建数据库连接字符串
db_uri = f"mysql+pymysql://{db_user}:{db_password}@{db_host}/{db_name}"

# 连接数据库
logger.info("正在连接数据库...")
db = SQLDatabase.from_uri(db_uri)
logger.info("数据库连接成功！")

# 检查环境变量
api_key = os.getenv("DEV_AGI_API_KEY")
base_url = os.getenv("DEV_AGI_URL")
logger.info(f"API Key: {api_key[:8]}...")
logger.info(f"Base URL: {base_url}")

# 设置 LLM（使用 GPT-3.5 Turbo 通过 DevAGI 接口）
llm = ChatOpenAI(
    model="qwen-plus",
    api_key=api_key,
    base_url=base_url,
    temperature=0.2
)

# 测试模型连接
try:
    logger.info("正在测试模型连接...")
    test_response = llm.invoke("Hello, how are you?")
    logger.info(f"模型连接成功！响应: {test_response.content[:50]}...")
except Exception as e:
    logger.error(f"模型连接失败: {e}")
    raise

# 创建 SQL 工具包
toolkit = SQLDatabaseToolkit(db=db, llm=llm)

# 创建 SQL 智能体
sql_agent = create_sql_agent(
    llm=llm,
    toolkit=toolkit,
    verbose=True
)

# 示例：使用智能体查询数据
def query_database(question):
    """
    使用 SQL 智能体查询数据库
    
    Args:
        question: 用户的查询问题
    
    Returns:
        智能体的回答
    """

    prompt = f"""-- language: SQL
### Question: {question}
### Response:
Here is the SQL query I have generated to 
answer the question `{question}`:
```sql
"""

    result = sql_agent.invoke(prompt)
    # 只返回输出部分
    return result.get('output', result)


if __name__ == "__main__":
    # 示例查询
    example_question = "获取每个产品类型下的平均保费，以及该产品类型下的产品数量，查询所有记录，不要限制数量，你在这个productinfo表里去查"
    print(f"查询问题: {example_question}")
    print("\n查询结果:")
    try:
        result = query_database(example_question)
        print(result)
    except Exception as e:
        print(f"查询失败: {e}")

