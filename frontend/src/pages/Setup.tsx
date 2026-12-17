import RigSetup from "../components/RigSetup";
import { PageTitle } from "../components/ui";

export default function SetupPage() {
  return (
    <div>
      <PageTitle title="Rig setup" sub="Connect this PC to the camera switch, find the cameras and save the camera list." />
      <RigSetup />
    </div>
  );
}
