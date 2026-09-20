import os
from dotenv import load_dotenv
import anthropic
import pandas as pd
from llm_summary.summary_data_pull import get_data

load_dotenv()

client = anthropic.Anthropic()

def generate_summary(text_to_summarize: pd.DataFrame) -> str:
    data_csv = text_to_summarize.to_csv(index=False)
    response = client.messages.create(
        model="claude-sonnet-5",
        max_tokens=4096,
        messages=[
            {
                "role": "user",
                "content": (
                    "You're summarizing a week of forecasted surf scores for Belmar, NJ. "
                    "Identify which days look best, note any standout conditions, and give "
                    "a short overall outlook for the week. The columsn labeled closest_match are the output"
                    "of a nearest neighbors meodel which are intended to compare forecast ays to days I have personally rated,"
                    "you can use thses as context if there are any notable ratings or comments."
                    "Keep it concise and casual, "
                    "suitable for a Discord message.\n\n"
                    f"{data_csv}"
                )
            }
        ]
    )
    for block in response.content:
        if block.type == "text":
            return block.text
    raise ValueError(
        f"No text block found in response (stop_reason={response.stop_reason}, "
        f"content_types={[b.type for b in response.content]})"
    )


if __name__ == "__main__":
    summary = generate_summary(get_data())
    print(summary)