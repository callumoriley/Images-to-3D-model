"""
Convert a stack of CT/MRI slice images (1.png, 2.png, ...) into a closed,
watertight OBJ mesh suitable for 3D printing.

Why the old version produced open meshes:
  marching cubes only creates a surface where the values cross the threshold
  *inside* the volume. Anywhere the object touched the edge of the volume (the
  first/last slice, or the border of an image) there was nothing on the other
  side, so the mesh was left with holes there. Padding the volume with a layer
  of empty voxels on every side forces the surface to close off.

Extra clean-up done here:
  - an explicit threshold instead of marching cubes' automatic guess
  - small disconnected specks (scan noise) are removed, so the slicer doesn't
    get thousands of tiny loose shells
  - optional filling of internal cavities, so the print is one solid shell
  - degenerate (zero-area) triangles and unused vertices are removed
  - the result is checked: every edge must be shared by exactly two triangles
"""

import os

import numpy as np
from PIL import Image
from scipy import ndimage
from skimage import measure

# ---------------------------------------------------------------------------
# Settings - change these to suit your scan
# ---------------------------------------------------------------------------
directory = "MRI/"                 # folder containing 1.png, 2.png, ...
output_file = "output_gpt_4.obj"

# Grey level (0-255) that separates the object from the background. Anything
# brighter than this is treated as solid. Bone in CT is usually bright, so
# something around 100-200 is a good place to start.
THRESHOLD = 128

# Physical size of one voxel as (row/Y, column/X, slice/Z). Set these to the
# pixel spacing and slice thickness of your scan (e.g. in mm) to get a model
# with the right proportions. (1, 1, 1) means 1 unit per pixel.
SPACING = (1.0, 1.0, 1.0)

# Connected pieces smaller than this many voxels are thrown away as noise.
# Set to 0 to keep everything.
MIN_COMPONENT_VOXELS = 1000

# If True, keep only the single largest connected piece.
KEEP_LARGEST_ONLY = False

# If True, enclosed hollow spaces inside the object are filled in, so the
# model is a single solid shell rather than having hidden internal surfaces.
FILL_INTERNAL_CAVITIES = True

# Gaussian blur (in voxels) applied before meshing to smooth out the
# staircase effect between slices. 0 disables it.
SMOOTHING_SIGMA = 1.0


# ---------------------------------------------------------------------------
# Load the slices into a 3D volume
# ---------------------------------------------------------------------------
def slice_number(filename):
    return int(os.path.splitext(filename)[0])


png_files = sorted(
    (f for f in os.listdir(directory)
     if f.lower().endswith(".png") and os.path.splitext(f)[0].isdigit()),
    key=slice_number,
)
if not png_files:
    raise SystemExit("No numbered PNG files found in " + directory)

print("Loading {} slices from {}".format(len(png_files), directory))

slices = []
for filename in png_files:
    with Image.open(os.path.join(directory, filename)) as img:
        slices.append(np.array(img.convert("L")))

shapes = {s.shape for s in slices}
if len(shapes) != 1:
    raise SystemExit("All slices must be the same size, found: {}".format(shapes))

# Shape is (rows, columns, slices). Note numpy images are (height, width).
volume = np.stack(slices, axis=-1)


# ---------------------------------------------------------------------------
# Work out which voxels are solid and clean up the result
# ---------------------------------------------------------------------------
mask = volume > THRESHOLD

if not mask.any():
    raise SystemExit("Nothing in the images is brighter than THRESHOLD={}".format(THRESHOLD))

labels, n_components = ndimage.label(mask)
if n_components > 1 and (MIN_COMPONENT_VOXELS > 0 or KEEP_LARGEST_ONLY):
    sizes = np.bincount(labels.ravel())
    sizes[0] = 0  # label 0 is the background
    if KEEP_LARGEST_ONLY:
        keep = np.zeros_like(sizes, dtype=bool)
        keep[np.argmax(sizes)] = True
    else:
        keep = sizes >= MIN_COMPONENT_VOXELS
        if not keep.any():  # don't throw away everything
            keep[np.argmax(sizes)] = True
    mask = keep[labels]
    print("Kept {} of {} connected pieces".format(int(keep.sum()), n_components))

if FILL_INTERNAL_CAVITIES:
    mask = ndimage.binary_fill_holes(mask)

# Pad with empty voxels on every side. This is what closes the mesh: the
# surface can never run off the edge of the volume, so it has to wrap around.
pad = int(np.ceil(3 * SMOOTHING_SIGMA)) + 2
field = np.pad(mask.astype(np.float32), pad, mode="constant", constant_values=0)

if SMOOTHING_SIGMA > 0:
    field = ndimage.gaussian_filter(field, SMOOTHING_SIGMA)

if field.max() <= 0.5:
    raise SystemExit("Object is too thin to survive smoothing; lower SMOOTHING_SIGMA")


# ---------------------------------------------------------------------------
# Build the surface
# ---------------------------------------------------------------------------
print("Running marching cubes")
verts, faces, normals, values = measure.marching_cubes(
    field, level=0.5, spacing=SPACING, allow_degenerate=False
)

# Undo the padding offset so the model sits where the original volume was
verts -= np.array(SPACING) * pad

# Remove any zero-area triangles and vertices no longer used by a face
v0, v1, v2 = verts[faces[:, 0]], verts[faces[:, 1]], verts[faces[:, 2]]
area = np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
faces = faces[area > 1e-12]

used = np.unique(faces)
remap = np.full(len(verts), -1, dtype=np.int64)
remap[used] = np.arange(len(used))
verts = verts[used]
faces = remap[faces]


# ---------------------------------------------------------------------------
# Check that the mesh is closed before writing it
# ---------------------------------------------------------------------------
edges = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
_, edge_counts = np.unique(edges, axis=0, return_counts=True)
open_edges = int(np.sum(edge_counts == 1))
non_manifold_edges = int(np.sum(edge_counts > 2))

# Signed volume (positive means the triangles face outwards)
v0, v1, v2 = verts[faces[:, 0]], verts[faces[:, 1]], verts[faces[:, 2]]
signed_volume = np.einsum("ij,ij->i", v0, np.cross(v1, v2)).sum() / 6.0
if signed_volume < 0:
    faces = faces[:, ::-1]  # flip so normals point outwards
    signed_volume = -signed_volume

print("Mesh: {} vertices, {} triangles".format(len(verts), len(faces)))
print("Open edges: {}, non-manifold edges: {}".format(open_edges, non_manifold_edges))
print("Enclosed volume: {:.3f} (cubic units of SPACING)".format(signed_volume))
if open_edges == 0 and non_manifold_edges == 0:
    print("Mesh is watertight")
else:
    print("WARNING: mesh is not fully watertight")


# ---------------------------------------------------------------------------
# Save the mesh as an OBJ file
# ---------------------------------------------------------------------------
# Vertices are written as (X = column, Y = row, Z = slice). Swapping two axes
# mirrors the model, so the triangle winding is reversed to keep the normals
# pointing outwards.
with open(output_file, "w") as f:
    f.write("# Generated by images2model_ChatGPT.py\n")
    for v in verts:
        f.write("v {:.6f} {:.6f} {:.6f}\n".format(v[1], v[0], v[2]))
    for face in faces:
        f.write("f {} {} {}\n".format(face[0] + 1, face[2] + 1, face[1] + 1))

print("Saved " + output_file)
