# -*- coding: utf-8 -*-
"""自测：按订单号三表联查"""

import pymysql

SQL = """
SELECT
  p.order_no,
  p.product_name,
  p.product_actual_sales,
  a.refund_reason,
  a.refund_success_amount,
  pr.merchant_service_issue
FROM order_product_item p
LEFT JOIN order_after_sales a ON p.order_no = a.display_order_no
LEFT JOIN order_problem pr ON p.order_no = pr.order_no
WHERE p.order_no = %s
LIMIT 5
"""

ORDER_NO = "1902125673135767127"


def main() -> None:
    conn = pymysql.connect(
        host="127.0.0.1",
        port=3306,
        user="root",
        password="",
        database="operationsdb",
        charset="utf8mb4",
        init_command="SET NAMES utf8mb4 COLLATE utf8mb4_unicode_ci",
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(SQL, (ORDER_NO,))
            rows = cursor.fetchall()
            columns = [desc[0] for desc in cursor.description]
            print(f"查询成功，返回 {len(rows)} 行")
            print("列名:", columns)
            for row in rows:
                print(row)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
