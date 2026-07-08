#!/usr/bin/env python3
"""
项目结构校验工具
遵循 Harness Engineering 核心理念：文档会腐烂，lint 规则不会
"""

import os
import sys
import json
import re
from typing import List, Dict, Optional


class ProjectStructureLinter:
    """项目结构校验器"""
    
    def __init__(self):
        self.required_files = {
            "src": [
                "__init__.py",
                "validator.py",
                "collector.py",
                "analyzer.py",
                "reporter.py",
                "qwen_client.py",
                "main.py"
            ],
            "tests": [
                "__init__.py",
                "test_validator.py"
            ],
            "spec": [
                "stock_research_with_akshare_spec.md"
            ]
        }
        
        self.errors: List[str] = []
    
    def check_directory(self, directory: str, required_files: List[str]) -> None:
        """检查目录是否包含所有必需的文件"""
        if not os.path.exists(directory):
            self.errors.append(f"ERROR: 目录 {directory} 不存在。请创建该目录。")
            return
        
        existing_files = os.listdir(directory)
        for file in required_files:
            if file not in existing_files:
                self.errors.append(f"ERROR: 目录 {directory} 中缺少必需文件 {file}。请创建该文件。")
    
    def check_imports(self, file_path: str) -> None:
        """检查文件中的导入是否符合规则"""
        if not os.path.exists(file_path):
            return
        
        with open(file_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
            
        for line_num, line in enumerate(lines, 1):
            line = line.strip()
            if line.startswith("from src.") or line.startswith("import src."):
                self.errors.append(f"ERROR: 文件 {file_path} 第 {line_num} 行使用了绝对导入：{line}。请使用相对导入，例如：from validator import StockReportValidator")
    
    def check_docstrings(self, file_path: str) -> None:
        """检查文件中的函数是否包含文档字符串"""
        if not os.path.exists(file_path):
            return
        
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
        
        # 匹配函数定义，包括类方法
        function_pattern = r"def\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(.*?\):"
        functions = re.findall(function_pattern, content)
        
        # 匹配文档字符串，包括多行
        docstring_pattern = r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\''
        docstrings = re.findall(docstring_pattern, content)
        
        # 检查每个函数是否有文档字符串
        for func in functions:
            # 跳过 __init__ 函数，因为它可能没有文档字符串
            if func == "__init__":
                continue
            
            # 检查函数定义后是否有文档字符串
            func_pos = content.find(f"def {func}")
            if func_pos == -1:
                continue
            
            # 查找函数定义后的第一个非空行
            func_end_pos = content.find(":", func_pos)
            if func_end_pos == -1:
                continue
            
            # 查找函数定义后的第一个文档字符串
            docstring_start = content.find('"""', func_end_pos)
            if docstring_start == -1:
                docstring_start = content.find("'''", func_end_pos)
            
            if docstring_start == -1:
                self.errors.append(f"ERROR: 文件 {file_path} 中的函数 {func} 缺少文档字符串。请添加文档字符串。")
    
    def check_report_structure(self, report_path: str) -> None:
        """检查报告结构是否符合要求"""
        if not os.path.exists(report_path):
            return
        
        try:
            with open(report_path, "r", encoding="utf-8") as f:
                report = json.load(f)
                
            required_fields = [
                "stock_code",
                "stock_name",
                "report_date",
                "overall_rating",
                "risk_factors",
                "dimensions"
            ]
            
            for field in required_fields:
                if field not in report:
                    self.errors.append(f"ERROR: 报告文件 {report_path} 中缺少必需字段 {field}。请添加该字段。")
            
            # 检查日期格式
            if "report_date" in report:
                from datetime import datetime
                try:
                    datetime.strptime(report["report_date"], "%Y-%m-%d")
                except ValueError:
                    self.errors.append(f"ERROR: 报告文件 {report_path} 中的日期格式不正确：{report['report_date']}。请使用 YYYY-MM-DD 格式。")
                    
        except json.JSONDecodeError:
            self.errors.append(f"ERROR: 报告文件 {report_path} 不是有效的 JSON 格式。请修复该文件。")
    
    def run(self) -> bool:
        """运行所有校验"""
        print("正在进行项目结构校验...")
        
        # 检查目录结构
        for directory, files in self.required_files.items():
            self.check_directory(directory, files)
        
        # 检查导入规则
        src_files = ["src/main.py", "src/reporter.py", "src/analyzer.py"]
        for file in src_files:
            self.check_imports(file)
        
        # 检查文档字符串
        src_files = ["src/validator.py", "src/collector.py", "src/analyzer.py", "src/reporter.py", "src/qwen_client.py"]
        for file in src_files:
            self.check_docstrings(file)
        
        # 检查报告结构
        report_files = ["report.json", "test_report_600519.json"]
        for file in report_files:
            self.check_report_structure(file)
        
        # 输出结果
        if self.errors:
            print(f"\n发现 {len(self.errors)} 个错误：")
            for error in self.errors:
                print(f"  {error}")
            return False
        else:
            print("\n项目结构校验通过！")
            return True


if __name__ == "__main__":
    linter = ProjectStructureLinter()
    success = linter.run()
    sys.exit(0 if success else 1)