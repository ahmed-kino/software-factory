import { LiveTerminal } from "./live-terminal";

export default async function LiveRunPage(props: PageProps<"/runs/[id]/live">) {
  const { id } = await props.params;
  return <LiveTerminal key={id} id={Number(id)} />;
}
