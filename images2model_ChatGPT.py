import numpy as np
from skimage import measure
from PIL import Image
import trimesh
import os

# Load the numbered PNG files (1.png, 2.png, ...) from a directory, in order, and stack them into a volume
directory = "MRI/"
files = sorted((f for f in os.listdir(directory) if f.endswith(".png")), key=lambda f: int(f.split(".")[0]))
volume = np.stack([np.array(Image.open(os.path.join(directory, f)).convert("L")) for f in files], axis=-1)

# Pad with a layer of empty voxels so the surface closes wherever the object touches the edge of the scan
volume = np.pad(volume, 1)

# Generate the mesh using the marching cubes algorithm
verts, faces, normals, values = measure.marching_cubes(volume)

# Make the normals point outwards and save the mesh as an OBJ file
mesh = trimesh.Trimesh(verts, faces) # add Z multiplier here, e.g. verts * [1, 1, z_scale]
mesh.fix_normals()
mesh.export("output_gpt_4.obj")
