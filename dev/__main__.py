"""Run the sandbox: ``python -m dev --help``."""

import argparse
import asyncio
import shlex

from .broker import HOST, Broker
from .openwb import ANONYMOUS_TOPICS, BRANCHES, IO_DEVICES, SimulatedOpenWB
from .simulator import Simulator

USER, PASSWORD = "homeassistant", "example-password"

COMMANDS = f"""Commands:
  add <kind> <name>     add an element, kind: {", ".join(BRANCHES)} or vehicle
  remove <id>           remove an element
  remove vehicle <id>   remove a vehicle
  rename <id> <name>    rename an element
  io <kind> <name>      add an I/O device, kind: {", ".join(IO_DEVICES)}
  action <id>           let an IO action begin or end
  charge <id>           let a chargepoint begin or stop charging
  template <name>       add a charge template
  assign <id> <id>      give a vehicle a charge template
  release <version>     publish a new version of openWB
  pause / resume        stop and start openWB's heartbeat
  restart               restart the broker
  certificate           restart the broker with a new certificate
  writes                show what Home Assistant wrote
  quit"""


def parse_arguments() -> argparse.Namespace:
    """Read the options."""
    parser = argparse.ArgumentParser(
        prog="python -m dev", description="A simulated openWB with made-up data."
    )
    parser.add_argument("--tls-port", type=int, default=28883)
    parser.add_argument("--port", type=int, default=21883, help="without encryption")
    parser.add_argument(
        "--user-management",
        action="store_true",
        help=f"require a login: {USER} / {PASSWORD}",
    )
    parser.add_argument(
        "--role",
        action="append",
        metavar="NAME",
        help="give the user only this role of openWB, such as chargepoint-2-access; "
        "can be repeated, and implies --user-management",
    )
    parser.add_argument("--prefix", default="openWB", help="as behind a bridge")
    parser.add_argument(
        "--missing",
        action="append",
        default=[],
        metavar="TOPIC",
        help="do not send this topic (without the prefix, + and # allowed)",
    )
    parser.add_argument("--version", default="2.4.0", help="version to report")
    options = parser.parse_args()
    options.user_management |= options.role is not None
    return options


async def main() -> None:
    """Run the broker and the simulated openWB until the user quits."""
    options = parse_arguments()
    broker = Broker(
        plain_port=options.port,
        tls_port=options.tls_port,
        accounts={USER: PASSWORD} if options.user_management else {},
        anonymous_topics=ANONYMOUS_TOPICS if options.user_management else None,
        prefix=options.prefix,
        roles=options.role and {USER: options.role},
    )
    with broker:
        simulator = Simulator(broker)
        openwb = SimulatedOpenWB(
            simulator.publish,
            prefix=options.prefix,
            missing=options.missing,
            user_management=options.user_management,
            version=options.version,
            slow=True,
        )
        async with simulator.run(openwb):
            print(f"{HOST}: port {broker.tls_port} (TLS), {broker.plain_port} (plain)")
            print(COMMANDS)
            while True:
                try:
                    line = await asyncio.to_thread(input, "> ")
                    if not await run_command(line, broker, simulator, openwb):
                        return
                except EOFError:
                    return
                except (KeyError, ValueError) as err:
                    print(f"Not possible: {err}")


async def run_command(
    line: str, broker: Broker, simulator: Simulator, openwb: SimulatedOpenWB
) -> bool:
    """Execute one command. Returns False to quit."""
    match shlex.split(line):
        case ["add", "vehicle", name]:
            print("ID", openwb.add_vehicle(name))
        case ["add", kind, name]:
            hierarchy = openwb.values["counter/get/hierarchy"]
            parent = hierarchy[0]["id"] if hierarchy else None
            print("ID", openwb.add(kind, name, parent=parent))
        case ["remove", "vehicle", vehicle]:
            openwb.remove_vehicle(int(vehicle))
        case ["remove", element]:
            openwb.remove(int(element))
        case ["rename", element, name]:
            openwb.rename(int(element), name)
        case ["io", kind, name]:
            print("ID", openwb.add_io_device(name, kind))
        case ["action", action]:
            active = openwb.values.get(f"io/action/{action}/timestamp") is not None
            openwb.set_io_action(int(action), active=not active)
        case ["charge", chargepoint]:
            charging = openwb.values[f"chargepoint/{chargepoint}/get/charge_state"]
            openwb.charge(int(chargepoint), charging=not charging)
        case ["template", name]:
            print("ID", openwb.add_template(name))
        case ["assign", vehicle, template]:
            openwb.assign_template(int(vehicle), int(template))
        case ["release", version]:
            openwb.release(version)
        case ["pause"]:
            simulator.running = False
        case ["resume"]:
            simulator.running = True
        case ["restart"]:
            await asyncio.to_thread(broker.stop)
            await asyncio.to_thread(broker.start)
        case ["certificate"]:
            broker.new_certificate()
            await asyncio.to_thread(broker.stop)
            await asyncio.to_thread(broker.start)
        case ["writes"]:
            print("\n".join(" ".join(write) for write in openwb.writes) or "nothing")
        case ["quit"]:
            return False
        case _:
            print(COMMANDS)
    return True


if __name__ == "__main__":
    asyncio.run(main())
