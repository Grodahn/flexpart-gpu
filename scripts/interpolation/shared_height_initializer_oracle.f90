program shared_height_initializer_oracle
  ! Load #264's binary32 column inputs, then call the original routines unchanged.
  use com_mod, only: ipin, loutrestart, numbnests
  use windfields_mod, only: nxmax, nymax, nuvzmax, nwzmax, nzmax, nx, ny, nz, &
    nxfield, nxmin1, nymin1, nuvz, nwz, height, akm, bkm, akz, bkz, aknew, bknew, &
    ps, tt2, td2, tth, qvh, alloc_fixedfields, alloc_windfields
  use verttransform_mod, only: verttransform_init, verttransform_ecmwf_heights
  implicit none
  integer :: input, output, x, y, k, matches
  integer :: selected_x, selected_y
  real, allocatable :: center(:,:,:), interface(:,:,:), pressure(:,:,:), density(:,:,:), conversion(:,:,:)
  character(len=1024) :: input_path, output_path

  call get_command_argument(1, input_path)
  call get_command_argument(2, output_path)
  open(newunit=input, file=trim(input_path), access='stream', form='unformatted', status='old', action='read')
  read(input) nx, ny, nz
  if (nx /= 65 .or. ny /= 41 .or. nz /= 138) error stop 'unexpected #264 grid or levels'
  nxmax=nx; nymax=ny; nxfield=nx; nxmin1=nx-1; nymin1=ny-1
  nuvz=nz; nwz=nz; nuvzmax=nz; nwzmax=nz; nzmax=nz
  ipin=0; loutrestart=-1; numbnests=0
  call alloc_fixedfields
  call alloc_windfields
  read(input) akm, bkm
  ! The original non-ETA ECMWF header constructs center coefficients this way.
  akz(1)=0.; bkz(1)=1.
  do k=2,nz
    akz(k)=0.5*(akm(k-1)+akm(k))
    bkz(k)=0.5*(bkm(k-1)+bkm(k))
  enddo
  aknew=akz; bknew=bkz
  read(input) ps(:,:,1,1), tt2(:,:,1,1), td2(:,:,1,1), tth(:,:,2:nz,1), qvh(:,:,2:nz,1)
  tth(:,:,1,1)=tt2(:,:,1,1); qvh(:,:,1,1)=0.
  close(input)

  call verttransform_init(1)
  allocate(center(0:nxmin1,0:nymin1,nz), interface(0:nxmin1,0:nymin1,nz), &
    pressure(0:nxmin1,0:nymin1,nz), density(0:nxmin1,0:nymin1,nz), conversion(0:nxmin1,0:nymin1,nz))
  call verttransform_ecmwf_heights(nxmin1,nymin1,tt2(:,:,1,1),td2(:,:,1,1),ps(:,:,1,1), &
    qvh(:,:,:,1),tth(:,:,:,1),pressure,density,conversion,center,interface)

  ! Recover the initializer's private coordinates by exact, unique matching
  ! against the independently evaluated original native geometry of every column.
  matches=0
  do y=0,nymin1
    do x=0,nxmin1
      if (all(center(x,y,:)==height)) then
        selected_x=x; selected_y=y
        matches=matches+1
      endif
    enddo
  enddo
  if (matches /= 1) error stop 'original profile does not identify a unique column'
  open(newunit=output, file=trim(output_path), status='new', action='write')
  write(output,'(2(I0,1X),ES24.16E3)') selected_x, selected_y, ps(selected_x,selected_y,1,1)
  do k=1,nz
    write(output,'(I0,1X,ES24.16E3)') k, height(k)
  enddo
  close(output)
end program shared_height_initializer_oracle
