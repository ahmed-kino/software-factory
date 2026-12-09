import { TaskDetail } from "./task-detail";

export default async function TaskPage(props: PageProps<"/tasks/[id]">) {
  const { id } = await props.params;
  return <TaskDetail id={Number(id)} />;
}
