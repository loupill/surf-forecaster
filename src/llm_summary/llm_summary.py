import os
from typing import Optional
from dotenv import load_dotenv
import anthropic
import pandas as pd
from llm_summary.summary_data_pull import get_data, get_look_alike_data

load_dotenv()

client = anthropic.Anthropic()

LOOK_ALIKE_INSTRUCTIONS = (
    "The second table lists, for each forecast day and time block, the most similar days I have "
    "personally rated (look-alike days from a nearest-neighbors model, up to 3 per block, separated by '||'). "
    "Each look-alike shows its date, my rating (1-5) and comment, then why it matches:\n"
    "- 'very similar' / 'similar' list the conditions that closely match the forecast\n"
    "- 'differs' lists the conditions that don't match, with the forecast's difference from the rated "
    "day (e.g. 'wind +7 mph' means the forecast is 7 mph windier than that rated day)\n"
    "- 'closer than X% of typical rated look-alike pairs' is match quality: 50% or more is a strong "
    "look-alike, under 15% is weak and should be mostly ignored\n"
    "neighbors_mean_rating is the average of my ratings across the look-alikes.\n"
    "When you lean on a past rating, say why the days are alike and note any important difference, "
    "e.g. 'same 11s SE swell as Oct 14 (you rated it a 4), but windier'. "
    "Don't cite weak matches as evidence.\n\n"
)


def generate_summary(text_to_summarize: pd.DataFrame, look_alikes: Optional[pd.DataFrame] = None) -> str:
    data_csv = text_to_summarize.to_csv(index=False)
    look_alike_section = ""
    if look_alikes is not None and not look_alikes.empty:
        look_alike_section = (
            LOOK_ALIKE_INSTRUCTIONS
            + "Look-alike days:\n"
            + look_alikes.to_csv(index=False)
        )

    response = client.messages.create(
        model="claude-sonnet-5",
        max_tokens=4096,
        messages=[
            {
                "role": "user",
                "content": (
                    "You're summarizing a week of forecasted surf scores for Belmar, NJ. "
                    "Identify which days look best, note any standout conditions, and give "
                    "a short overall outlook for the week. "
                    "Keep it concise and casual, suitable for a Discord message.\n\n"
                    f"Hourly forecast:\n{data_csv}\n"
                    f"{look_alike_section}"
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
    summary = generate_summary(get_data(), get_look_alike_data())
    print(summary)
