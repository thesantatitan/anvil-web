# Drive an end effector with your own code

Put an end effector of your own on an arm when your own code drives it: a dexterous hand, or a gripper on a controller
of its own. Your code commands it and tells the stack where it stands; the stack sends it nothing of its own, so
teleop's grip and a policy's do not reach it. The viewer draws it where it stands, and an episode records it beside
every tick, so a dataset can hold it. This runs in the sim as it is, where the sim moves the end effector itself; on
the arms, your driver does.

```python
--8<-- "drive_an_external_gripper.py"
```

1. **Put its URDF and meshes in a folder.** Any URDF of it will do: [`read_gripper`][anvil.workcell.read_gripper]
   hangs its root link from the arm's `hand`, finds a mesh named by a `package://` path in the folder by its file name, and
   adds a `hand_tcp` tool frame where it has none. A folder with no `gripper.yaml`, or one saying `external: true`,
   reads as an [`ExternalGripper`][anvil.workcell.ExternalGripper]: set it as the arm's gripper, with the CAN IDs your
   code uses if it shares the arm's bus. [`import_gripper`][anvil.workcell.import_gripper] reads the same and lists
   everything it assumed.
2. **Say what the URDF cannot.** In `gripper.yaml`, each field optional: `mount`, where the URDF's root sits on the
   arm's flange; `tcp_xyz_m`, the tool point; and `mass_kg`, what the unit weighs, which the arm holds itself up
   against, so give it for a URDF without masses.
   [`Gripper.write_template`][anvil.workcell.Gripper.write_template] writes the Anvil Gripper's folder to start from,
   every field explained. Its URDF carries the Anvil Gripper's drive friction in a `<dynamics>` tag, which slows a jaw
   the sim drives; take it out, or put your own in its place.
3. **Find its joints.** [`RobotLayout.external_joints`][anvil.workcell.RobotLayout.external_joints] names each joint
   of its URDF that moves on its own, by its name in the composed URDF. A finger that mimics another follows the one
   it mimics, so it is never driven itself.
4. **Command it.** [`Runtime.command_external`][anvil.control.Runtime.command_external] takes positions by name, in
   radians, or meters for a prismatic joint. Nothing else commands it: to close it on teleop's trigger or a policy's
   grip, your code reads that and commands it.
5. **Drive it to the command, and report where it stands.** Every tick carries each joint in
   [`Snapshot.external`][anvil.control.Snapshot.external] as an
   [`ExternalJointState`][anvil.control.ExternalJointState]: its latest command with when it came, and where it
   stands. On the arms, your driver moves the end effector to `q_commanded` and says where it stands with
   [`Runtime.report_external`][anvil.control.Runtime.report_external]. In the sim, the sim moves it and measures it
   itself, and that measurement is where it stands.

An episode records the external joints on `/robot/external`, each tick's measured, reported and commanded positions
with when each came and who commanded it, and poses them in `/robot/joint_states` for Foxglove. To put them in a
dataset, name that channel's fields in a feature: [choose what a dataset holds](choose-dataset-features.md) says how.

The collision stop does not check the links the external joints move, since where they stand is not known on the tick
it judges. Keep your end effector clear of the arms and the scene yourself.

The web app takes the same commands and reports over HTTP, as `PUT /api/v1/robot/external/commanded` and
`PUT /api/v1/robot/external/reported`, and its Robot page draws the end effector where it stands.
