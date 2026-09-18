from datetime import datetime, timezone
from airflow import DAG
from airflow.operators.python import PythonOperator

from llm_summary_generation import generate_summary_output
from look_alike_days.nearest_neighbors import main


with DAG (
    dag_id = 'generate_llm_forecast',
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    schedule="0 18 * * 0",
    catchup=False,
    tags = ["surf", "ai_summary"]
) as dag:

    nearest_neighbors = PythonOperator(
        task_id = 'nearest_neighbors',
        python_callable = main
    )

    generate_llm_sumary = PythonOperator(
        task_id = 'generate_llm_summary',
        python_callable = generate_summary_output
    )


    # Set task dependencies
    nearest_neighbors >> generate_llm_sumary

