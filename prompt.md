**数据清洗**

# 商量列表 embedding
1. 编写python代码,代码文件保存到@data 文件夹内，打开@美团/商品列表.xlsx 文件，打印前5行数据，显示全部列；
2.@c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\4.txt:8-124 读取 @美团/商品列表.xlsx  从第3行开始进行扫描，当前列的每行数据都是空数据的话，就把当前列删除掉，当前列的数据都是一样的话，也把当前列删除掉；
3.修改@data/read_product_list.py 代码，当前@美团/商品列表.xlsx 文件做了调整，重新进行扫描，打印前20行数据，显示全部列；
4.@c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\5.txt:8-124 帮我整理数据表的字段含义，写入到@spec/数据.md 内；

# 商品分类销售文件进行特殊字符标记，方便后面进行层次切分（商品数据embedding）
5.编写python代码，代码文件保存到@data 文件夹内，打开@美团/商品数据/商品分类销售/20260101-20260131-鲸条甄选超市_大居店_-二级类目-商品分类热销榜1781771335490.csv ，打印前20行数据，显示全部列；
6.@c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\5.txt:8-125 扫描@美团/商品数据/商品分类销售/20260101-20260131-鲸条甄选超市_大居店_-二级类目-商品分类热销榜1781771335490.csv 文件的所有行数据，写入.md文件，md文件内分一级类目、二级类目、三级类目，类目内有原价销售额、原价销售额占比等数据，md文件保存到@美团/商品数据/商品分类销售 文件夹内，这个文件后续我要用来切片使用，使用层次切片；
7.帮我修改下 @data/read_category_sales.py 代码，直接读取@美团/商品数据/商品分类销售 文件夹内所有的.csv文件，生成对应的.md文件，请参考@美团/商品数据/商品分类销售/20260101-20260131-鲸条甄选超市_大居店_-商品分类热销榜.md ；

# 服务数据embedding
8.编写python代码，代码文件保存到@data 文件夹内，打开@美团/服务数据/评价数据/20260101-20260131--鲸条甄选超市_大居店_-评价分析明细-1781771579451.csv 文件，打印钱10行数据，显示全部列；
9.@c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\4.txt:8-106 把评价提交日期列的数据修改为yyyy-mm-dd，当前列的每行数据都是空数据的话，就把当前列删除掉，当前列的数据都是一样的话，也把当前列删除掉；
10.帮我修改下 @data/read_review_data.py 代码，直接读取@美团/服务数据/评价数据 文件夹内所有的.csv文件，按照上一步的步骤进行数据清洗；

# 交易数据
11.编写python代码，代码文件保存到@data 文件夹内，打开@美团/交易数据/门店财务明细/门店财务明细_鲸条甄选超市（大居店）_20260101_20260131_255310932_1782290962155.csv 文件，打印前5行数据，显示全部列
12.@c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\4.txt:251-280 把开始时间、结束时间列的数据格式修改为yyyy-mm-dd，当前列的每行数据都是空数据的话，就把当前列删除掉，当前列的数据都是一样的话，也把当前列删除掉；
13.帮我修改下 @data/read_store_finance_detail.py  代码，直接读取@美团/交易数据/门店财务明细  文件夹内所有的.csv文件，按照上一步的数据清洗逻辑进行处理文件；

14.编写python代码，代码文件保存到@data 文件夹内，打开@美团/交易数据/门店成交明细/20260101-20260131-鲸条甄选超市_大居店_-门店成交明细-1782291115737.csv ，打印前5行数据，显示全部列
15. @c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\4.txt:345-393   数据清洗逻辑：把开始时间、结束时间列的数据格式修改为yyyy-mm-dd，当前列的每行数据都是空数据的话，就把当前列删除掉，当前列的数据都是一样的话，也把当前列删除掉；
然后重新扫描@美团/交易数据/门店成交明细 文件夹内所有的.csv文件，按照数据清洗逻辑进行处理文件；

# 流量数据
16.编写python代码，代码文件保存到@data文件夹内，打开@美团/流量数据/流量渠道明细/流量渠道明细数据_分天_鲸条甄选超市（大居店）_20260101_20260130_255310932_1782291595414.csv 文件，打印前5行数据，显示全部列；
17.@c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\4.txt:435-507 数据清洗逻辑：把日期列的数据格式修改为yyyy-mm-dd，当前列的每行数据都是空数据的话，就把当前列删除掉，当前列的数据都是一样的话，也把当前列删除掉；然后重新扫描@美团/流量数据/流量渠道明细  文件夹内所有的.csv文件，按照数据清洗逻辑进行处理文件

18.编写python代码，代码文件保存到@data文件夹内，打开@美团/流量数据/门店流量明细/流量明细数据_分天_鲸条甄选超市（大居店）_20260101_20260130_255310932_1782291502427.csv  文件，打印前5行数据，显示全部列；
19.@c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\4.txt:351-458 数据清洗逻辑：把日期列的数据格式修改为yyyy-mm-dd，当前列的每行数据都是空数据的话，就把当前列删除掉，当前列的数据都是一样的话，也把当前列删除掉；然后重新扫描 @美团/流量数据/门店流量明细  文件夹内所有的.csv文件，按照数据清洗逻辑进行处理文件

# 处理订单数据，放到sql
20.编写python代码，代码文件保存到@data 文件夹内，打开@美团/订单数据/商品数据/商品数据_鲸条甄选超市（大居店）_20260101_20260131_255310932_1781770524603.csv ，打印前10行，显示全部列；
21.数据清洗：1.编码改为UTF-8；2.含制表符 \t 和首尾空白的字段，把空白与制表符 \t 删除；3.日期列的数据使用下单时间列的数据，格式为yyyy-mm-dd;4.列数据内都是相同的，就把该列删除掉，店铺名称、店铺ID、店铺所在城市列这3列除外； @c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\5.txt:8-139  

22.编写python代码，代码文件保存到@data 文件夹内，打开@美团/订单数据/售后订单数据/售后订单数据_鲸条甄选超市（大居店）_20260419_20260430_255310932_1781771633740.csv ，打印前10行，显示全部列；
23.@c:\Users\28670\.cursor\projects\d-dev-CursorDemo-OperationsAgnet\terminals\5.txt:268-333 数据清洗：1.含制表符 \t 的字段，把制表符 \t 删除；2.列数据内都是相同的，就把该列删除掉，店铺名称、店铺ID、店铺所在城市列这3列除外；

24.扫描@美团/订单数据 文件夹内所有的文件，我想把它们数据放到mysql数据库内，你给我设计下
25.本地MySql： 连接到 MySQL：
db_user = "root"
db_password = ""
db_host = "127.0.0.1:3306"
db_name = "operationsdb"，你帮我在本地数据库创建表，并且测试时下，一个订单号是否可以多表联查出数据？

**数据装箱**

# vanna mysql处理
## vanna 核心参数 
"n_results_ddl": 5,        # 最多召回几条表结构DDL
    "n_results_documentation": 3, # 最多召回几条业务文档
    "n_results_sql": 2          # 最多召回几条历史SQL样例

26.编写python代码，代码文件保存到@data/sql文件夹内，使用vanna框架，向量库用 LanceDB，LLM 用 AGICTO接口，使用qwen3.7-plus模型，调用LLM模型，参考@at/DEV_AGI进行LLM请求.py；
embedding嵌入，使用D:\dev\models\BAAI文件夹内的bge-m3模型；
初始化 Vanna 实例：
 n_results_ddl = 2 ，
 n_results_documentation = 5，
 n_results_sql = 5，确保所有相关表的 DDL 都能召回到 prompt 里；
链接本地数据库MySQL：db_user = "root"
db_password = ""
db_host = "127.0.0.1:3306"
db_name = "operationsdb"，
参考@at/sql_vanna.py；
27.@data/sql/sql_vanna.py 启动 Vanna Web 界面
28.当前没有使用LLM生成sql语句，你可以参考下@at/sql_vanna.py ，但是里面的模型调用，请参考@at/DEV_AGI进行LLM请求.py ，并且使用qwen3.7-plus模型。
29.@data/sql/sql_vanna.py 代码里面的prompt需要优化下，设置角色、背景等，让LLM幻觉更少
30.帮我把向量库内旧版文档记录（共 8 条）删除
31.把@data/sql/sql_vanna.py 内的prompt内容，统一放到prompt.yaml内，以后涉及到prompt都要放在项目根目录下,用于提示词的管理；
32.@data/sql/sql_vanna.py 代码内为什么有多套相同的代码，能不能优化下代码，可以相同作用的代码只写一个方法，其他地方进行引用，初始化，而不是重复使用或者重复初始化；
33.把 @data/sql/sql_vanna.py 代码内的环境变量写在@config.yaml 内，标记好是vanna_sql的环境变量，备注好。然后@data/sql/sql_vanna.py 的代码使用@config.yaml 的环境变量
34.基于@data/sql/sql_vanna.py 代码，以及mysql、lancedb库，写一份当前行为 spec文件，是.md格式，不要修改任何文件，方面后面代码管理，这个spec文件保存到@spec ；
35.@spec/sql_vanna.md 只有mysql的表关联关系，没有梳理代码业务逻辑，以及架构图流程图等，有哪些核心方法调用也没有，你重新补充下；
36.你帮我重新写下spec文档，请参考@spec/rag_qa.md,重新扫描@data/sql/sql_vanna.py内的代码，修改@spec/sql_vanna.md 文件，

# Embedding：bge-m3、faiss-gpu、LanceDB向量库、切片策略：层级切片、BM25、rerank
37.我想基于这套知识库做一个AI问答功能，你设计一下应该怎么做，只输出方案md文件，md文件保存到@spec 文件夹内，不写代码，使用本地bge-m3嵌入模型生成向量，（本地路径：D:/dev/models/BAAI/bge-m3），然后将向量储存到Faiss引索结构；
进行数据持久化：保存Faiss索引文件（.faiss）、元数据信息（.pkl）、页码映射关系（page_info.pkl）,向量库用 LanceDB,扫描@美团 文件夹内所有的文件，除了@美团/订单数据 文件不需要扫描，其他的都需要扫描，切片策略:1. csv、xlsx文件按照行来切片，md文件按照#来切片，
38.把sql+vanna的业务逻辑在@spec/rag_qa.md 文件内删除掉，这次只在向量库内查找信息；
39.增加 BM25 混合检索（向量 + 关键词融合，提升精确匹配（如 SKU 码、订单号片段））、Rerank（使用 bge-reranker 对 top_k 结果重排序）、层次切片 + 父块召回（MD 检索到子块时自动追加父块上下文）、faiss-gpu（GPU 加速大规模索引）；
40.这个美团数据是店铺名称：鲸条甄选超市（大居店），店铺ID：29800447，店铺所在城市：上海，把这个也写到向量库内，为以后多门店扩展使用；
41.按照 @spec/rag_qa.md 来实现代码 ；
42.在控制台打印输入query检索，可展示用户query的检索结果，展示检索到的切片以及相应过程日志，同步到@spec/rag_qa.md 与@data/rag/rag_qa.py 内；
43.@data/rag/rag_qa.py 内prompt加入反幻觉约束、日期时间规则（用户提问涉及日期但未明确年份时（如「5月19日」「5-19」），默认使用当前年份；用户说「今天」「昨天」「本月」「上周」等相对时间时，以当前日期 {current_date} 为基准推算；用户明确写出年份时（如「2025年5月19日」），严格使用用户指定的年份）；从现在开始修改的东西都需要同步到@spec/rag_qa.md 与@data/rag/rag_qa.py ；
44.根据@spec/rag_qa.md,生成TDD（红-绿-重构）测试代码.py都统一集中在@tests文件夹保存并且管理，测试方案更新到@spec/rag_qa.md 内。
45.@requirements.txt 内的库都带上版本号，参考：pandas==2.3.0；
46.@spec/rag_qa.md 内16.4 TDD 迭代建议（切片准确性验证）的验证问题少了，你根据这4个问题为种子问题，再生成20个问题，验证切片的准确性，并且使用@pytest.mark.integration进行全链路search测试；
47.运行测试文件；
48.帮我执行建库并再跑集成测试；
49.暂时用不到的超大文件（商品列表.xlsx），先把其他文件进行embedding 进行建库；
50.把商品列表.xlsx进行embedding建库
51.帮我删除掉 美团/商品数据 所有embedding相关的数据，包括faiss向量引索等，不进行重建。我需要调整切片策略，避免后面切片的数据跟这里出现重复的情况，所以把涉及 美团/商品数据 的数据全部删除干净，并且你自己自检下，确保数据删除干净了
52.帮我去重，并且重构 @美团/商品数据/商品分类销售 ，按照@spec/rag_qa.md 切片策略进行建库；
# 商品销售数据太多，需要更换切片策略
53.扫描 @美团/商品数据/商品销售 文件夹内所有的.csv文件，给我推荐几个切片策略，给出置信度；
54.按照方案2来执行，导入前去重（完全重复行），然后按行切片；
55.重新看下@spec/rag_qa.md 的测试方案，是否需要修改？能不能匹配上最新的切片以及向量，尤其是测试用例
56.优化下@data/rag/rag_qa.py 代码，可以相同作用的代码只写一个方法，其他地方进行引用，初始化，而不是重复使用或者重复初始化；
57.我要做一个美团运营AI助手，在@agent 文件内，编写python代码，使用qwen-agent，调用@data/rag/rag_qa.py 以及@data/sql/sql_vanna.py ，sql是function call，给我几个方案，给出置信度；


# 综合
1.把@sql/sql_vanna.py内的数据库配置，放到@config.yaml内，以后我要修改数据库直接在config.yaml内修改即可。
2.帮我验证下，sql链接正常吗？
3.为什么调用数据库查询，要用几十秒？哪里花了时间？列出每个阶段的用时
4.帮我删除 额外接入的 LangChain SQL Agent逻辑，确保sql能够正常使用，你自检下
5.在调用工具那标记时间：结束时间 - 调用时间，单位ms，在start calling那行展示；
6.扫描整个项目，按照规则：TOML 管配置，YAML 管长文本 prompt，你帮我新增config.toml，按照规则把配置放到这个文件内，把prompt放到prompt.yaml内，最后你在@tests 文件夹内，新建一个.py文件，测试下；
7.读取@data 文件夹内，read_开头的文件，它们是数据清洗脚本，你帮我先做代码优化，比如重复的逻辑，只使用一个方法即可，哪里有风险等；
8.你根据修改好的.py文件，帮我写下对应的spec文档，请参考@spec/rag_qa.md；
9.扫描@agent 代码，我要做一个Agentic Search助手，你帮我设计下方案，并且给出置信度；
10.扫描项目文件，帮我填写下github README.md，使用中文，并且需要什么配置项，环境，怎么启动项目等，都描述清楚，并且每个模块是啥，在哪个路径；
11.我想把@meituan_assistant.py 里面的Qwen-Agent更换为nanobot框架，前端使用gradio界面代替qwen-agent中的WebUi，帮我规划下，先不要编写代码，给出方案，我先确定好，方案要给出置信度
12.页面上显示执行过程；
13.重启web服务；
14.你帮我设计一下，当用户query时，进行query改写，更好的进行向量库检索，给我设计3个方案，给出置信度，不要写代码
15.加入langgraph排版，llm改写query后，根据意图进行双引擎搜索，sql与rag，根据上面的方案填充下，给出3个方案，给我看下 ，给出置信度，（仍不写代码）。
16.方案二的tdd帮我编写下，我看下，（仍不写代码）。
17.你安装方案二来执行，并且把TTD方案也编写好，同时把对应的.md文件也修改好。
18.进行集成测试 python -m pytest tests/test_langgraph_search_integration.py -v -m integration
19.修复失败的用例，给出修复3个修复方案，以及置信度
20.修复失败的用例，给出修复3个修复方案，以及置信度，先不要编写代码，方案让我看下
21.执行这个方案，并且优化TDD，多进行测试，尤其是跟假通过相关的测试，避免过拟合
22.你查看整个项目，写一个AGENTS.md，AGENTS.md不能超过 60 行，AGENTS.md只有关键路标，不写具体规则，AGENTS.md存放在项目根目录下。
23.我已经接入了dingtalk聊天，现在我能用钉钉发送消息吗
24.把钉钉配置迁到 config.toml 里持久化
25.机器人回复的时候，只返回结果即可。不需要返回$ curl -s "wttr.in/Hangzhou?format=%l:+%c…
26.回复的结果拟人话，可以有emji，不要显示数据来源
27.后续都给我使用温暖事务风，这是样例：关于5月份的订单，我这边已整理完毕，本月总计是4,932单 📊。记录到prompt内
28.在钉钉内每次只能回复一个问题，不管是在群聊，还是单聊，如果上一个问题没有回复的情况下，有人再问机器人问题，机器人就拟人化回复下，别着急，我已经在为你抓紧查询啦！目前进度很稳，预计40秒左右就能出结果~这段时间麻烦稍等片刻，等我把答案梳理清楚反馈给你，咱们再无缝衔接下一个问题，我一直在线陪着你~
29.别着急，我已经在为你抓紧查询啦！目前进度很稳，预计40秒左右就能出结果这段时间麻烦稍等片刻，等我把答案梳理清楚反馈给你，咱们再无缝衔接下一个问题，我一直在线陪着你  ====》 这个提示语也要加上emoji表情符，并且里面40s的时间，是当前问题查询的预计时间，要预计的时间;
30.钉钉机器人回复，能不能这样回复，以钉钉回复的形式，大家在群里可以知道机器人回复的是哪个人的问题。
31.钉钉群聊，是都多个人，只会回复一个问题，还是可以多个人都可以提问题，只是单个人提多个问题，上一个问题没回答完，就不可以提下一个问题 ===》 按人隔离
32.你帮我拟定下 **COT Prompt模板** ，先不编写代码，给我几版看下，并且给出置信度
33.采用「二 + 三」，你出个终稿，仍可不写代码
34.按照总稿编写代码
35.把COT prompt模板终稿写到@spec内，并且同步到@spec/agentic_search.md。
36.扫描项目，更新@README.md 与@spec/agentic_search.md 文件，以及@AGENTS.md 文件。
37.你读取下@美团 文件夹内的所有文件，有哪些是新增的文件，我要把新增的文件进行数据清洗，然后该存数据库的存数据库，该存向量库的切片存向量库，先不要写代码，我看下你自己能找到清洗代码，并且进行数据清楚不；记得把@商品分类销售 文件夹内cvs删除掉，避免向量库有重复数据。
37.目前向量库、faiss、数据库是否有重复数据
38.生成TDD（红-绿-重构）测试代码.py都统一集中在@tests文件夹保存并且管理，测试下6月份的数据库、向量库是否导入正常，是否会影响之前的数据。
39.nanobot可以设置多agent模式吗
40.@data/read_category_sales.py 新增，CSV转为markdown文件后，就把csv文件删除掉；
41.@spec/data_cleaning.md 这个文件内，把对应数据清洗的脚本引用也加上，方面后续我查看时，可以直接点击引用跳转到相应脚本查看代码；
42.有统一的数据清洗脚本入口吗？以后我新增美团相关数据时，直接执行一个入口脚本，它就会去扫描@美团 内所有新增的文件，然后进行相关的数据清洗；
43.在上诉方案内，再新增一个TDD方案，新的数据清洗完成后，会自动进行TDD（红-绿-重构）测试代码验证：1.会新增测试方案，验证新的数据导入成功；2.看下之前的老数据是否正常，避免新数据导入有问题，影响老数据。
44.这个方案ok，你帮我进行下一步的实现；
45.你查看@agent/meituan_assistant.py 文件，写一份spec文档：agent.md，参考@spec/agentic_search.md 文件。agent.md文档内必须包含用户业务流程图，业务流程图方便我以后查看，用户问题过来后，进行意图识别，然后去走哪些流程。
46.扫描 @spec 文件夹内所有的.md文件，把.md文件进行优化，请参考@at/spec模板.md；
47.更新 @spec 文件内的所有.md文件（除@spec/Harness改造方案.md 之外），更新@README.md文件，顺便把什么场景下跑 Harness，使用什么命令跑，也归档到对应的spec文档内。
48.帮我检查下向量库、数据库是否有冗余数据、重复数据；
49.运行 python harness/run.py --all；
50.你扫描整个项目，进行更换LLM模型，把 llm_model = "qwen3.6-plus" 改为 qwen3.7-plus；
51.你看下@tests/agent_integration_cases.py 文件，生成spec文件：agent_test.md，这个文件内要有测试用例表格，请参考@at/spec模板.md 

# MCP服务
1.@agent 文件夹内，nanobot agent新增高德地图MCP，stdio：{
  "mcpServers": {
    "amap-maps": {
      "args": [
        "-y",
        "@amap/amap-maps-mcp-server"
      ],
      "command": "npx",
      "env": {
        "AMAP_MAPS_API_KEY": "b063da63f655d757b8b5c3faa8aeb431"
      }
    }
  }
} ==========》 MCP新增好后，进行测试，做上海一天旅游攻略。
2.用户在提问时，会LLM进行意图识别，如果是地图类（地理位置、骑行、步行、交通有关）使用高德地图MCP；如果是纯天气类，使用 weather skill（read_file + exec curl）；运营类若涉及天气/地图，分别调用 weather skill 或高德 MCP；

# Skill
1.我想安装 openclaw skills install @steipete/weather，到nanobot，要怎么进行设置;
2.修改下，纯天气类的必须走weather skill

# Harness
1.帮我梳理下方案，给出置信度，你可以在我这个方案上进行优化，至少给出3个方案，每个方案都要有置信度。Harness改造方案：扫描@spec 文件内所有的.md文件，根据最新修改的内容，去修改相应代码（符合Harness的 Lint代码级规则），代码修改好后，你帮我看下@tests 文件内的测试脚本是否覆盖所有场景，如果没有覆盖的话，你按照TDD（红-绿-重构）方案补充新的测试脚本，测试脚本ok的情况下，编写Harness Verify验证器，请参考@at/Harness验证.py ，并且进行验证。编写项目级的结构检查器，请参考@at/Harness约束.py 。整个方案使用Guides（引导器） + Sensors 传感器，两者结合 = 先引导提高首次成功率，再检测兜底，形成闭环，- **引导器：** AGENTS.md 告诉 Agent 项目结构、Spec.md 定义约束、Prompt提示词模板引导 Qwen 按格式分析。
- **传感器：** 代码级Lint 检查报告结构、Linter 检查项目结构、pytest 运行所有测试。**Inform 告知：Agent 该做什么 => Constrain 约束：Agent 不能做什么 => Verify 验证：Agent 做得对不对!!!**

# 集成测试用例
1.有针对agent的集成测试的TDD方案吗？；

2.当前方案测试用例太少，高德MCP以seed_map_01为种子测试用例，丰富到10条测试用例，比如上海宝山区沪太公路6369号周边有什么店铺、上海一日游之类的问题；weather skill以seed_weather_01为种子测试用例，丰富到10条测试用例，比如杭州今天天气，未来5天南昌的天气，明天会有7级大风，上海明天天气在下午3点会下雨，记得带雨伞等；agentic_search 数据库以seed_ops_02为种子测试用例，丰富到20条测试用例，比如4月23日与4月24日的订单数比对，5月份与6月份销售额是多少等问题；agentic_search 向量库以seed_ops_01为种子测试用例，丰富到20条测试用例，比如4月份的门店成交数据比5月份多了多少，6月份的评价分析等；agentic_search 数据库+向量库混合查询以 「4月胶带胶水类目销售额以及4月份的订单数量，计算得到平均每天单价是多少」为种子测试用例，丰富到20条测试用例；运营问题以agentic_search+高德 MCP，当前店铺位置是否有其他同类性店铺，有的话，竞争压力大，单量肯定会少，单价有一定概率降低等，丰富到10条测试用例；运营问题以agentic_search+高德 MCP+当时的天气（使用高德 MCP自己的天气技能），下雨天、店铺周边店铺多，也有影响单价、单量，丰富到10条测试用例；运营问题以agentic_search+weather skill，无高德 MCP使用时，可以单独使用weather skill技能，下雨天，单量可能会多，单价可能会低，丰富到10条测试用例。运营问题以ext_neg_01为种子问题，丰富到10条测试用例。

3.进行集成测试，如果有Bug，不用通知我，直接进行修复，直到集成测试全部为绿（通过），最后再运行 python harness/run.py --all；
4.继续执行 Agent 110 条 live 集成 + 新一轮「全量 integration 跑到全绿」，如果有Bug，不用通知我，直接进行修复，直到集成测试全部为绿（通过），最后再运行 python harness/run.py --all；
5.当前集成测试跑到哪里了；
6.你重新从as_sql套件开始进行集成测试，因为我修改了map类 相关问题，所以要重新从as_sql套件开始测试，如果有Bug，不用通知我，直接进行修复，直到集成测试全部为绿（通过），最后再运行 python harness/run.py --all；










