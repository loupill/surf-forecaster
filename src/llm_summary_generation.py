from llm_summary.summary_data_pull import get_data, get_look_alike_data
from llm_summary.llm_summary import generate_summary
from discord_webhook import send_discord_message


def generate_summary_output():
    data = get_data()
    look_alikes = get_look_alike_data()
    summary = generate_summary(text_to_summarize=data, look_alikes=look_alikes)
    send_discord_message(summary)

    return summary

if __name__ == "__main__":
    output = generate_summary_output()
    print(output)
