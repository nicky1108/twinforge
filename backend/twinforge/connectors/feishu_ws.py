"""Keep the optional SDK's synchronous event loop in its own process."""

import os
import sys


def main():
    import lark_oapi as lark

    pipe = sys.stdout
    sys.stdout = sys.stderr

    def forward(data):
        print(lark.JSON.marshal(data), file=pipe, flush=True)

    dispatcher = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(forward)
        .register_p2_im_message_recalled_v1(forward)
        .build()
    )
    lark.ws.Client(
        os.environ["APP_ID"],
        os.environ["APP_SECRET"],
        event_handler=dispatcher,
        log_level=lark.LogLevel.ERROR,
    ).start()


if __name__ == "__main__":
    main()
